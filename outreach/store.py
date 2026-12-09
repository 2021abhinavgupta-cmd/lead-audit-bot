"""
Persistence for outreach leads (schema v19, storage/db.py).

Same conventions as storage/import_store.py: every function opens its own
short lived connection against db.DB_PATH read at call time (so the test
suite's temp DB monkeypatching works), rows come back as dicts with the JSON
columns decoded in place by _decode. Nothing here deletes a lead: archiving
sets archived_reason/archived_at and hides the row from default lists (D3).
"""
import json
import sqlite3
from datetime import datetime, timezone

from outreach import leads
from storage import db

# Every column a caller may write. id, created_at and updated_at are managed here.
_COLUMNS = (
    "company", "contact_name", "contact_role", "email", "website", "instagram_handle",
    "industry", "geography", "revenue_band", "sells_d2c", "brand_visible",
    "source", "source_ref", "auto_snapshot_json", "score", "score_json",
    "status", "archived_reason", "archived_at", "last_error",
    "subject_1", "body_1", "variant_1", "pdf_path", "pdf_sha256", "queued_at",
    "batch_id", "touch1_sent_at", "touch1_message_id", "touch1_history_id",
    "touch2_due_at", "touch2_sent_at", "touch2_history_id", "replied_at", "inactive_reason",
    "reached_transport", "subject_2", "body_2", "allow_no_name", "allow_override",
)
_WRITABLE = frozenset(_COLUMNS)
_JSON_FIELDS = {"auto_snapshot_json": dict, "score_json": dict}
_BOOL_FIELDS = ("sells_d2c", "brand_visible", "reached_transport", "allow_no_name", "allow_override")
# Statuses a lead may only hold while it has an Instagram handle.
_NEEDS_HANDLE = ("ready", "queued")


def now_sql() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def version_stamp() -> str:
    """updated_at: UTC with microseconds, so two writes in the same second
    still differ (the queue step compares it before setting a lead queued)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _connect() -> sqlite3.Connection:
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _decode(row: sqlite3.Row) -> dict:
    lead = dict(row)
    for name, kind in _JSON_FIELDS.items():
        try:
            value = json.loads(lead[name]) if lead.get(name) else kind()
        except (TypeError, ValueError):
            value = kind()
        lead[name] = value if isinstance(value, kind) else kind()
    for name in _BOOL_FIELDS:
        lead[name] = bool(lead.get(name))
    return lead


def _prepare(fields: dict) -> dict:
    """Validate and encode caller fields for a write. Raises ValueError on an
    unknown column or a value outside the fixed vocabularies."""
    fields = dict(fields)
    if "auto_snapshot" in fields:  # friendlier alias for the JSON column
        fields["auto_snapshot_json"] = fields.pop("auto_snapshot")
    bad = set(fields) - _WRITABLE
    if bad:
        raise ValueError(f"Not writable: {sorted(bad)}")
    if "instagram_handle" in fields:
        fields["instagram_handle"] = leads.normalise_handle(fields["instagram_handle"]) or None
    if "email" in fields:
        fields["email"] = (fields["email"] or "").strip().lower() or None
    if "geography" in fields and fields["geography"] not in leads.GEOGRAPHIES:
        raise ValueError(f"Unknown geography: {fields['geography']!r}")
    if "revenue_band" in fields and fields["revenue_band"] not in leads.REVENUE_BANDS:
        raise ValueError(f"Unknown revenue band: {fields['revenue_band']!r}")
    if "status" in fields and fields["status"] not in leads.STATUSES:
        raise ValueError(f"Unknown status: {fields['status']!r}")
    if fields.get("archived_reason") is not None and fields["archived_reason"] not in leads.ARCHIVE_REASONS:
        raise ValueError(f"Unknown archive reason: {fields['archived_reason']!r}")
    if fields.get("source") is not None and fields["source"] not in leads.SOURCES:
        raise ValueError(f"Unknown source: {fields['source']!r}")
    for name in _BOOL_FIELDS:
        if name in fields:
            # Strict, like the score: "false", "no" or 2 are not a ticked box.
            fields[name] = 1 if leads._checked(fields[name]) else 0
    for name, kind in _JSON_FIELDS.items():
        if name in fields and not isinstance(fields[name], str):
            fields[name] = json.dumps(fields[name] or kind())
    return fields


def create_lead(fields: dict) -> int:
    """Insert a lead and return its id. `status` defaults to leads.base_status
    (needs_research without a handle), `geography` to other. Industry is stored
    as given: an unapproved industry is a queue blocker, not a store error."""
    fields = _prepare(fields)
    fields.setdefault("geography", "other")
    fields.setdefault("revenue_band", "unknown")
    fields.setdefault("status", leads.base_status(fields))
    if fields["status"] in _NEEDS_HANDLE and not fields.get("instagram_handle"):
        raise ValueError(f"A lead without an Instagram handle cannot be {fields['status']!r}")
    names = list(fields)
    conn = _connect()
    try:
        # Column names come from the whitelist above, never from the caller's input.
        cur = conn.execute(
            f"INSERT INTO outreach_leads ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
            [fields[n] for n in names],
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_lead(lead_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM outreach_leads WHERE id = ?", (lead_id,)).fetchone()
        return _decode(row) if row else None
    finally:
        conn.close()


def list_leads(*, status: str | None = None, geography: str | None = None,
               include_archived: bool = False) -> list[dict]:
    """Leads newest first. Archived leads only with include_archived=True."""
    where, params = [], []
    if not include_archived:
        where.append("archived_at IS NULL")
    if status:
        where.append("status = ?")
        params.append(status)
    if geography:
        where.append("geography = ?")
        params.append(geography)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    conn = _connect()
    try:
        rows = conn.execute(f"SELECT * FROM outreach_leads {clause} ORDER BY id DESC", params).fetchall()
        return [_decode(r) for r in rows]
    finally:
        conn.close()


def update_lead(lead_id: int, *, only_if_status: tuple | None = None, only_if_updated_at: str | None = None,
                only_if_active: bool = False, only_if_geography: str | None = None, **fields) -> bool:
    """Update a lead and refresh updated_at. With only_if_status the write is a
    compare and set: it applies only while the lead is still in one of those
    statuses (a bare string is one status; an empty set matches nothing, so
    nothing is written). only_if_updated_at applies it only while updated_at
    still holds that value (nothing else wrote the row since it was read);
    only_if_active only while the lead is not archived; only_if_geography only
    while the lead is still in that geography. Returns True if a row changed.

    A lead is ready or queued only while it has an Instagram handle: setting
    either status on a lead whose resulting handle is empty raises ValueError,
    and clearing the handle of a ready or queued lead drops it back to
    needs_research (a lead already in its sequence keeps its status)."""
    if isinstance(only_if_status, str):
        only_if_status = (only_if_status,)
    if only_if_status is not None and len(only_if_status) == 0:
        return False
    fields = _prepare(fields)
    if not fields:
        return False
    target = fields.get("status")
    clearing_handle = "instagram_handle" in fields and not fields["instagram_handle"]
    if target in _NEEDS_HANDLE and clearing_handle:
        raise ValueError(f"A lead without an Instagram handle cannot be {target!r}")

    sets = [f"{name} = ?" for name in fields]
    params: list = list(fields.values())
    if clearing_handle and "status" not in fields:
        sets.append("status = CASE WHEN status IN ('ready', 'queued') THEN 'needs_research' ELSE status END")
    sql = f"UPDATE outreach_leads SET {', '.join(sets)}, updated_at = ? WHERE id = ?"
    params += [version_stamp(), lead_id]
    if target in _NEEDS_HANDLE and "instagram_handle" not in fields:
        # The handle stays as stored, so it must already be there.
        sql += " AND COALESCE(instagram_handle, '') != ''"
    if only_if_status is not None:
        sql += f" AND status IN ({', '.join('?' * len(only_if_status))})"
        params.extend(only_if_status)
    if only_if_updated_at is not None:
        sql += " AND updated_at IS ?"
        params.append(only_if_updated_at)
    if only_if_active:
        sql += " AND archived_at IS NULL"
    if only_if_geography is not None:
        sql += " AND geography = ?"
        params.append(only_if_geography)
    conn = _connect()
    try:
        if target in _NEEDS_HANDLE and "instagram_handle" not in fields:
            row = conn.execute("SELECT instagram_handle FROM outreach_leads WHERE id = ?", (lead_id,)).fetchone()
            if row is not None and not row["instagram_handle"]:
                raise ValueError(f"A lead without an Instagram handle cannot be {target!r}")
        changed = conn.execute(sql, params).rowcount > 0
        conn.commit()
        return changed
    finally:
        conn.close()


def archive(lead_id: int, reason: str) -> None:
    """Mark a lead archived (off target). Kept in the table, never deleted."""
    if reason not in leads.ARCHIVE_REASONS:
        raise ValueError(f"Unknown archive reason: {reason!r}")
    update_lead(lead_id, archived_reason=reason, archived_at=now_sql())


def delete_lead(lead_id: int) -> bool:
    """Remove a lead and its audits (owner decision, 2026-11-23: only for a lead
    that was never emailed; the service checks that). True when a row was removed."""
    conn = _connect()
    try:
        conn.execute("DELETE FROM outreach_audits WHERE lead_id = ?", (lead_id,))
        removed = conn.execute("DELETE FROM outreach_leads WHERE id = ?", (lead_id,)).rowcount > 0
        conn.commit()
        return removed
    finally:
        conn.close()


def unarchive(lead_id: int) -> None:
    update_lead(lead_id, archived_reason=None, archived_at=None)


def find_active_by_email(email: str) -> list[dict]:
    """Non archived leads with this email (case insensitive), newest first."""
    address = (email or "").strip().lower()
    if not address:
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM outreach_leads WHERE lower(trim(email)) = ? AND archived_at IS NULL "
            "ORDER BY id DESC",
            (address,),
        ).fetchall()
        return [_decode(r) for r in rows]
    finally:
        conn.close()


def find_by_handle(handle: str) -> dict | None:
    """The lead with this Instagram handle (any accepted spelling of it): a non
    archived one first, else the newest archived one. None when there is none."""
    normalised = leads.normalise_handle(handle)
    if not normalised:
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM outreach_leads WHERE instagram_handle = ? "
            "ORDER BY (archived_at IS NOT NULL), id DESC LIMIT 1",
            (normalised,),
        ).fetchone()
        return _decode(row) if row else None
    finally:
        conn.close()


# ---------------------------------------------------------------- the follow-up (Task 9)

# Statuses a reply moves to replied_manual: anything where the lead is (or was)
# in its sequence and no stronger outcome is recorded. A lead mid send
# (sending_1 / sending_2) is left to its sender; the reply checker's next scan
# (or the sender's own pre send check) catches it. Unsubscribed and bounced
# leads keep their status.
REPLY_STOPS = ("queued", "sent_1", "inactive", "check_delivery", "failed")
BOUNCE_STOPS = ("sent_1", "inactive", "check_delivery", "failed")


def due_followups(now_utc: datetime) -> list[dict]:
    """Non archived sent_1 leads whose touch2_due_at has passed, oldest due
    first. Includes the ones past their window (the sequence marks those
    inactive without sending)."""
    if now_utc.tzinfo is not None:
        now_utc = now_utc.astimezone(timezone.utc).replace(tzinfo=None)
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM outreach_leads WHERE status = 'sent_1' AND archived_at IS NULL "
            "AND touch2_due_at IS NOT NULL AND touch2_due_at <= ? ORDER BY touch2_due_at, id",
            (now_utc.strftime("%Y-%m-%d %H:%M:%S"),),
        ).fetchall()
        return [_decode(r) for r in rows]
    finally:
        conn.close()


def _set_status_by_email(email: str, status: str, allowed: tuple, extra: dict) -> int:
    address = (email or "").strip().lower()
    if not address:
        return 0
    conn = _connect()
    try:
        # Narrowed in SQL (_prepare stores emails trimmed and lowercased), then
        # compared exactly in Python (SQLite's lower() is ASCII only).
        rows = conn.execute(
            f"SELECT id, email FROM outreach_leads WHERE (email = ? OR lower(trim(email)) = ?) "
            f"AND status IN ({', '.join('?' * len(allowed))})", (address, address, *allowed)
        ).fetchall()
        ids = [r["id"] for r in rows if (r["email"] or "").strip().lower() == address]
        changed = 0
        for lead_id in ids:
            sets = ", ".join(f"{k} = ?" for k in extra)
            changed += conn.execute(
                f"UPDATE outreach_leads SET status = ?, {sets + ', ' if sets else ''}updated_at = ? "
                f"WHERE id = ? AND status IN ({', '.join('?' * len(allowed))})",
                (status, *extra.values(), version_stamp(), lead_id, *allowed),
            ).rowcount
        conn.commit()
        return changed
    finally:
        conn.close()


def mark_replied(email: str, *, at: str) -> int:
    """Any genuine reply stops every automated touch: every lead with this
    address in REPLY_STOPS becomes replied_manual ("Replied - Manual") with
    replied_at. Returns the number of leads changed."""
    return _set_status_by_email(email, "replied_manual", REPLY_STOPS, {"replied_at": at})


def mark_bounced(email: str) -> int:
    """A bounce matched to a send to this address: its leads in BOUNCE_STOPS
    become bounced. Returns the number of leads changed."""
    return _set_status_by_email(email, "bounced", BOUNCE_STOPS, {})


# Statuses the Replies inbox's Unsubscribe tag moves to unsubscribed (Task 10).
# A lead mid send (sending_1 / sending_2) is left to its sender, whose last
# moment suppression check stops it; one already unsubscribed stays as it is;
# check_delivery stays too, so the owner still sees that a send may have
# gone out (the suppression already blocks any further send).
UNSUBSCRIBE_STOPS = ("needs_research", "ready", "queued", "sent_1", "inactive", "replied_manual",
                     "bounced", "failed")


def mark_unsubscribed(email: str) -> int:
    """Every lead with this address in UNSUBSCRIBE_STOPS becomes unsubscribed.
    Returns the number of leads changed."""
    return _set_status_by_email(email, "unsubscribed", UNSUBSCRIBE_STOPS, {})


def mark_unsubscribed_by_id(lead_id: int) -> int:
    """This lead becomes unsubscribed when its status is in UNSUBSCRIBE_STOPS
    (1), else nothing changes (0)."""
    return 1 if update_lead(lead_id, only_if_status=UNSUBSCRIBE_STOPS, status="unsubscribed") else 0


def lead_id_for_history(history_id) -> int | None:
    """The outreach lead whose day 1 or day 4 send is this email_history row
    (newest first), or None."""
    if history_id is None:
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id FROM outreach_leads WHERE touch1_history_id = ? OR touch2_history_id = ? "
            "ORDER BY id DESC LIMIT 1", (history_id, history_id),
        ).fetchone()
        return row["id"] if row else None
    finally:
        conn.close()


# A lead is "in its sequence" from its day 1 send until it is settled.
SEQUENCE_STATUSES = ("sent_1", "sending_2", "inactive", "check_delivery")


def find_sequence_leads_by_domain(domain: str) -> list[dict]:
    """Leads in their sequence whose email is at `domain` (exactly), newest
    first. The reply checker matches an unthreaded reply from someone else at
    the lead's company with this (never for a free mail domain)."""
    domain = (domain or "").strip().lower().rstrip(".")
    if not domain:
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM outreach_leads WHERE status IN ({', '.join('?' * len(SEQUENCE_STATUSES))}) "
            "AND lower(email) LIKE ? ORDER BY id DESC", (*SEQUENCE_STATUSES, f"%@{domain}"),
        ).fetchall()
        return [_decode(r) for r in rows
                if (r["email"] or "").strip().lower().rsplit("@", 1)[-1] == domain]
    finally:
        conn.close()
