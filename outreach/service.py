"""
Outreach lead flows behind the /api/outreach routes (Task 7): add a lead from
the Social or Full Audit result or from Import, edit it, archive off target
leads (preview, then the operator confirms; D3: never deleted), and queue it.

Queueing runs every gate (queue_blockers), renders the day 1 and day 4 copy
from the manual audit (D5) with outreach/copy.py, checks both against the copy
rules, builds the long client PDF from the manual audit (reporting/social_pdf.py,
contact = the outreach Reply-To, each finding's marked screenshots inline) and
stores it under PDF_DIR with its sha256. Nothing here sends email. Any later
edit of a queued lead (here), of its audit (outreach/audits.save_manual_audit)
or of its screenshots (audits.save_screenshot) puts it back to ready and
clears the rendered copy and PDF.

Errors are FlowError(status_code, detail) with detail a dict carrying
"message" and "code"; app.py maps them to HTTP (the _import_call pattern).
"""
import base64
import hashlib
import json
import os
import re
import tempfile
from datetime import date
from io import BytesIO

import config
from emailer import outreach_config, send_guard
from outreach import audits, leads, store
from outreach import contact as contact_rules
from outreach import copy as outreach_copy
from reporting import report as reporting_report
from reporting import social_pdf
from storage import db, import_store

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PDF_DIR = os.path.join(BASE_DIR, "data", "outreach", "pdfs")

# Audit screenshots in the client PDF (social_pdf caps them at 3 a finding
# and 12 in all): scaled to at most this width, PNGs over SHOT_PNG_KEEP_BYTES
# re-encoded as JPEG, and the queue is blocked when the embedded images pass
# MAX_PDF_SHOT_BYTES (the PDF goes out as an email attachment).
SHOT_MAX_WIDTH_PX = 1400
SHOT_JPEG_QUALITY = 80
SHOT_PNG_KEEP_BYTES = 400_000
MAX_PDF_SHOT_BYTES = 8 * 1024 * 1024

# Fields an operator (or a source tab) may set. Status, score, rendered copy
# and sequence columns are never taken from a request.
EDITABLE = (
    "company", "contact_name", "contact_role", "email", "website", "instagram_handle",
    "industry", "geography", "revenue_band", "sells_d2c", "brand_visible", "allow_no_name", "allow_override",
)
CREATE_ONLY = ("source", "source_ref", "auto_snapshot")
# What is kept of a Social / Full Audit result (the old AI email is not).
SNAPSHOT_KEYS = ("platform", "profile", "issues", "lead_score", "audience_quality", "engagement", "note")
MAX_SNAPSHOT_BYTES = 500_000
_TEXT_LIMITS = {"company": 200, "contact_name": 120, "contact_role": 120, "email": 254, "website": 500,
                "instagram_handle": 200, "industry": 200, "source_ref": 200}

# A lead in flight or waiting for its follow-up keeps its identity, and so
# does one whose day 1 may have been delivered (check_delivery: never resent).
LOCKED_STATUSES = ("sending_1", "sent_1", "sending_2", "check_delivery")
# Statuses whose value follows the handle (needs_research <-> ready).
_PRE_SEND = ("needs_research", "ready", "queued")
_RENDERED_CLEARED = {"subject_1": None, "body_1": None, "variant_1": None, "pdf_path": None,
                     "pdf_sha256": None, "queued_at": None, "batch_id": None, "subject_2": None, "body_2": None}
_EMAIL_RE = re.compile(r'^[^@\s,;<>"()\[\]\\]+@[^@\s,;<>"()\[\]\\]+\.[^@\s,;<>"()\[\]\\]+$')

STATUS_LABELS = {
    "needs_research": "Needs Research", "ready": "Ready", "queued": "Queued", "sending_1": "Sending day 1",
    "sent_1": "Day 1 sent", "sending_2": "Sending day 4", "inactive": "Inactive",
    "replied_manual": "Replied - Manual", "bounced": "Bounced", "unsubscribed": "Unsubscribed",
    "failed": "Failed", "check_delivery": "Check delivery",
}


class FlowError(Exception):
    """A user facing failure carrying the HTTP status the route should return."""

    def __init__(self, status_code: int, detail):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def _fail(status_code: int, message: str, code: str, **extra) -> FlowError:
    return FlowError(status_code, {"message": message, "code": code, **extra})


def _load(lead_id: int) -> dict:
    lead = store.get_lead(lead_id)
    if lead is None:
        raise _fail(404, "No such outreach lead.", "lead_not_found")
    return lead


# ---------------------------------------------------------------- shaping input

def _clean_fields(fields: dict, allowed: tuple) -> dict:
    """Validate a request's fields against `allowed` and the store's
    vocabularies. Raises FlowError 422 listing every problem."""
    if not isinstance(fields, dict):
        raise _fail(422, "Expected a JSON object.", "invalid_fields")
    unknown = sorted(set(fields) - set(allowed))
    if unknown:
        raise _fail(422, f"Unknown or read only fields: {', '.join(unknown)}.", "invalid_fields",
                    problems=[f"{n}: not allowed" for n in unknown])
    out, problems = {}, []
    for name, value in fields.items():
        if name in _TEXT_LIMITS:
            if value is not None and not isinstance(value, str):
                problems.append(f"{name}: expected text")
                continue
            value = (value or "").strip()
            if len(value) > _TEXT_LIMITS[name]:
                problems.append(f"{name}: at most {_TEXT_LIMITS[name]} characters")
                continue
        out[name] = value
    if "email" in out and out["email"] and not _EMAIL_RE.match(out["email"]):
        problems.append("email: not a valid email address")
    if out.get("geography") is not None and out["geography"] not in leads.GEOGRAPHIES:
        problems.append(f"geography: one of {', '.join(leads.GEOGRAPHIES)}")
    if out.get("revenue_band") is not None and out["revenue_band"] not in leads.REVENUE_BANDS:
        problems.append(f"revenue_band: one of {', '.join(leads.REVENUE_BANDS)}")
    if "source" in out and out["source"] not in leads.SOURCES:
        problems.append(f"source: one of {', '.join(leads.SOURCES)}")
    for name in ("sells_d2c", "brand_visible", "allow_no_name", "allow_override"):
        if name in out and not isinstance(out[name], (bool, int, str)):
            problems.append(f"{name}: expected true or false")
    raw_handle = out.get("instagram_handle")
    if raw_handle:
        handle = leads.normalise_handle(raw_handle)
        if not handle:
            problems.append("instagram_handle: not an Instagram username or profile link")
        out["instagram_handle"] = handle
    if problems:
        raise _fail(422, "Some fields are not valid: " + "; ".join(problems) + ".", "invalid_fields",
                    problems=problems)
    for name in ("geography", "revenue_band"):
        if name in out and out[name] is None:
            out.pop(name)
    return out


def _snapshot(raw) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _fail(422, "auto_snapshot must be an object.", "invalid_fields")
    kept = {k: raw[k] for k in SNAPSHOT_KEYS if k in raw}
    if len(json.dumps(kept, default=str)) > MAX_SNAPSHOT_BYTES:
        raise _fail(422, "auto_snapshot is too large.", "invalid_fields")
    return kept or None


def _snapshot_handle(snapshot: dict | None) -> str:
    profile = (snapshot or {}).get("profile")
    if not isinstance(profile, dict):
        return ""
    if str(profile.get("platform") or "instagram").lower() != "instagram":
        return ""
    return leads.normalise_handle(profile.get("handle") or profile.get("username") or "")


def _duplicate(email: str | None, handle: str | None, *, exclude: int | None = None) -> dict | None:
    """The active (non archived) lead already holding this email or handle."""
    if email:
        for lead in store.find_active_by_email(email):
            if lead["id"] != exclude:
                return lead
    if handle:
        lead = store.find_by_handle(handle)
        if lead and not lead.get("archived_at") and lead["id"] != exclude:
            return lead
    return None


def _duplicate_error(existing: dict) -> FlowError:
    return _fail(409, f"This lead already exists (outreach lead {existing['id']}, "
                      f"{existing.get('company') or existing.get('email') or existing.get('instagram_handle')}).",
                 "duplicate", lead_id=existing["id"])


# ---------------------------------------------------------------- scoring

def audit_warnings(lead_id: int) -> list[str]:
    """Things that do not stop a send but leave a gap in the PDF: a finding
    without its marked screenshot gets a page with nothing to look at."""
    manual = _manual_audit(lead_id)
    if not manual:
        return []
    shot_for = {s.get("finding") for s in manual.get("screenshots") or [] if isinstance(s, dict)}
    out = []
    for n, f in enumerate(manual.get("findings") or [], 1):
        if isinstance(f, dict) and n not in shot_for:
            out.append(f"Finding {n} ({f.get('label') or 'untitled'}) has no marked screenshot, so its PDF page has a gap. "
                       "Run Audit with Claude again or add one under Screenshots.")
    return out


def _manual_audit(lead_id: int) -> dict | None:
    return audits.get_audits(lead_id)["manual"]


def rescore(lead_id: int) -> dict:
    """Recompute and store the lead's score from its effective audit."""
    lead = _load(lead_id)
    result = leads.score(lead, leads.effective_numbers(lead, audits.effective_audit(lead_id)))
    store.update_lead(lead_id, score=result["score"], score_json=result)
    return result


# ---------------------------------------------------------------- create

def create_from_payload(payload: dict) -> dict:
    """A lead from the Social or Full Audit tab (or typed by hand). The handle
    falls back to the snapshot's Instagram profile; status follows the handle
    (needs_research without one); the score is computed from the snapshot."""
    if not isinstance(payload, dict):
        raise _fail(422, "Expected a JSON object.", "invalid_fields")
    payload = dict(payload)
    snapshot = _snapshot(payload.pop("auto_snapshot", None))
    fields = _clean_fields(payload, EDITABLE + ("source", "source_ref"))
    if not fields.get("instagram_handle"):
        fields["instagram_handle"] = _snapshot_handle(snapshot)
    fields.setdefault("source", "manual")
    existing = _duplicate(fields.get("email"), fields.get("instagram_handle"))
    if existing:
        raise _duplicate_error(existing)
    if snapshot:
        fields["auto_snapshot"] = snapshot
    fields = {k: v for k, v in fields.items() if v not in ("", None)}
    try:
        lead_id = store.create_lead(fields)
    except ValueError as e:
        raise _fail(422, str(e), "invalid_fields")
    if snapshot:
        audits.save_auto_audit(lead_id, snapshot)
    rescore(lead_id)
    print(f"[Outreach] lead {lead_id} added from {fields['source']}")
    return store.get_lead(lead_id)


def create_from_import(import_lead_ids: list[int]) -> dict:
    """Copy import leads into outreach (name, email, organisation, domain,
    industry text, country -> geography). Archived, suppressed, missing and
    already present leads are skipped with a reason. Import rows have no
    Instagram handle, so they land as needs_research."""
    created, skipped = [], []
    for raw_id in dict.fromkeys(import_lead_ids or []):
        try:
            import_id = int(raw_id)
        except (TypeError, ValueError):
            skipped.append({"id": raw_id, "reason": "not_found"})
            continue
        row = import_store.get_lead(import_id)
        if row is None:
            skipped.append({"id": import_id, "reason": "not_found"})
            continue
        if row.get("archived_at"):
            skipped.append({"id": import_id, "reason": "archived"})
            continue
        email = (row.get("email") or "").strip().lower()
        if not email or not _EMAIL_RE.match(email):
            skipped.append({"id": import_id, "reason": "no_email"})
            continue
        if db.is_suppressed(email):
            skipped.append({"id": import_id, "reason": "suppressed"})
            continue
        if row.get("status") == "sent" or db.has_been_emailed(email):
            # Never cold email someone twice (controller ruling).
            skipped.append({"id": import_id, "reason": "already_emailed"})
            continue
        if _duplicate(email, None):
            skipped.append({"id": import_id, "reason": "duplicate"})
            continue
        fields = {
            "company": (row.get("organization") or "").strip()[:200] or None,
            "contact_name": (row.get("person_name") or "").strip()[:120] or None,
            "contact_role": (row.get("person_title") or "").strip()[:120] or None,
            "email": email,
            "website": (row.get("domain") or "").strip()[:500] or None,
            "industry": (row.get("industry") or "").strip()[:200] or None,
            "geography": leads.geography_from_country(row.get("country")),
            "source": "import",
            "source_ref": str(import_id),
        }
        lead_id = store.create_lead({k: v for k, v in fields.items() if v is not None})
        rescore(lead_id)
        created.append(store.get_lead(lead_id))
    print(f"[Outreach] {len(created)} import leads added, {len(skipped)} skipped")
    return {"created": created, "skipped": skipped}


# ---------------------------------------------------------------- edit

def _remove_pdf(path: str | None) -> None:
    """Delete a stored PDF, only ever inside PDF_DIR. Best effort."""
    if not path:
        return
    try:
        real = os.path.realpath(path)
        if os.path.dirname(real) == os.path.realpath(PDF_DIR) and os.path.isfile(real):
            os.remove(real)
    except Exception as e:
        print(f"[Outreach] could not remove the old PDF {path}: {e}")


def remove_stale_pdf(lead_id: int, path: str | None) -> None:
    """Remove a PDF this lead no longer uses: the row is read again first and
    the file it points to now is never deleted (a later queue may have
    written the same file)."""
    if not path:
        return
    current = (store.get_lead(lead_id) or {}).get("pdf_path")
    try:
        if current and os.path.realpath(current) == os.path.realpath(path):
            return
    except Exception:
        return
    _remove_pdf(path)


def update_fields(lead_id: int, fields: dict) -> dict:
    """Edit a lead. The status follows the handle (base_status) while the lead
    has not been sent; a queued lead goes back to ready with its rendered copy
    and PDF cleared. A lead in its sequence cannot be edited. Returns
    {"lead", "unqueued"}."""
    lead = _load(lead_id)
    if lead["status"] in LOCKED_STATUSES:
        raise _fail(409, f"This lead is '{lead['status']}' and cannot be edited now.", "lead_in_sequence")
    fields = _clean_fields(fields, EDITABLE)
    if not fields:
        return {"lead": lead, "unqueued": False}
    for name in ("email", "instagram_handle"):
        if name in fields and not fields[name]:
            fields[name] = None
    email = fields.get("email") if "email" in fields else None
    handle = fields.get("instagram_handle") if "instagram_handle" in fields else None
    existing = _duplicate(email, handle, exclude=lead_id)
    if existing:
        raise _duplicate_error(existing)

    unqueued = False
    if lead["status"] in _PRE_SEND:
        merged = dict(lead, **fields)
        fields["status"] = leads.base_status(merged)
        if lead["status"] == "queued":
            fields.update(_RENDERED_CLEARED)
            unqueued = True
    try:
        changed = store.update_lead(lead_id, only_if_status=(lead["status"],), **fields)
    except ValueError as e:
        raise _fail(422, str(e), "invalid_fields")
    if not changed:
        raise _fail(409, "The lead changed while saving; reload it and try again.", "lead_changed")
    if unqueued:
        remove_stale_pdf(lead_id, lead.get("pdf_path"))
        print(f"[Outreach] lead {lead_id} edited while queued, put back to ready")
    rescore(lead_id)
    return {"lead": store.get_lead(lead_id), "unqueued": unqueued}


def unqueue(lead_id: int) -> dict:
    """Put a queued lead back to ready and clear its rendered copy and PDF."""
    lead = _load(lead_id)
    if lead["status"] != "queued":
        raise _fail(409, f"This lead is '{lead['status']}', not queued.", "not_queued")
    if not store.update_lead(lead_id, only_if_status=("queued",), status=leads.base_status(lead),
                             **_RENDERED_CLEARED):
        raise _fail(409, "The lead changed meanwhile; reload it.", "lead_changed")
    remove_stale_pdf(lead_id, lead.get("pdf_path"))
    return store.get_lead(lead_id)


def archive(lead_id: int, reason: str) -> dict:
    """Archive an outreach lead (kept, never deleted). A queued lead is
    unqueued first so no rendered copy or PDF is left behind."""
    if reason not in leads.ARCHIVE_REASONS:
        raise _fail(422, f"Unknown archive reason '{reason}'.", "invalid_reason")
    lead = _load(lead_id)
    if lead["status"] == "queued":
        try:
            unqueue(lead_id)
        except FlowError:
            pass  # moved on meanwhile; archiving still applies
    store.archive(lead_id, reason)
    print(f"[Outreach] lead {lead_id} archived ({reason})")
    return store.get_lead(lead_id)


def unarchive(lead_id: int) -> dict:
    """Bring an archived lead back, unless another active lead already holds
    its email or handle (409 duplicate)."""
    lead = _load(lead_id)
    existing = _duplicate(lead.get("email"), lead.get("instagram_handle"), exclude=lead_id)
    if existing:
        raise _duplicate_error(existing)
    store.unarchive(lead_id)
    return store.get_lead(lead_id)


# ---------------------------------------------------------------- off target

def off_target_preview() -> dict:
    """Import and outreach leads (not archived) that look off target, each with
    the suggested reason and the words that matched. Archives nothing."""
    out_import = []
    for row in import_store.unarchived_targeting_rows():
        hit = leads.off_target_suggestion(row.get("industry"), row.get("organization"))
        if hit:
            out_import.append({"id": row["id"], "name": row.get("organization") or row.get("person_name") or "",
                               "industry": row.get("industry") or "", "status": row.get("status"), **hit})
    out_outreach = []
    for lead in store.list_leads():
        hit = leads.off_target_suggestion(lead.get("industry"), lead.get("company"))
        if hit:
            out_outreach.append({"id": lead["id"], "name": lead.get("company") or lead.get("email") or "",
                                 "industry": lead.get("industry") or "", "status": lead.get("status"), **hit})
    return {"import": out_import, "outreach": out_outreach}


def delete(lead_id: int) -> dict:
    """Delete a lead that was never emailed (owner decision: the brief's D3 says
    archive, but a test or wrong lead may be removed). A lead that was sent, is
    sending, may have been delivered or whose address was emailed before is
    refused: its history stops anyone being emailed twice, so archive it."""
    import shutil
    lead = _load(lead_id)
    email = (lead.get("email") or "").strip().lower()
    if (lead["status"] not in ("needs_research", "ready", "queued") or lead.get("touch1_sent_at")
            or lead.get("reached_transport") or (email and db.has_been_emailed(email))):
        raise _fail(409, "This lead was emailed (or is being emailed), so it cannot be deleted: its record stops "
                    "anyone being emailed twice. Archive it instead.", "lead_was_emailed")
    pdf = lead.get("pdf_path")
    store.delete_lead(lead_id)
    _remove_pdf(pdf)
    try:
        root = os.path.realpath(audits.SHOTS_DIR)
        folder = os.path.realpath(os.path.join(root, str(int(lead_id))))
        if os.path.dirname(folder) == root and os.path.isdir(folder):
            shutil.rmtree(folder, ignore_errors=True)
    except Exception as e:  # the lead is gone; leftover pictures are only clutter
        print(f"[Outreach] could not remove the screenshots of lead {lead_id}: {e}")
    print(f"[Outreach] lead {lead_id} deleted")
    return {"deleted": lead_id}


def archive_many(items: list[dict]) -> dict:
    """Archive exactly the leads the operator confirmed. Every item names its
    kind ("import" | "outreach"), id and reason; an unknown reason or kind
    refuses the whole request (422) before anything is archived."""
    if not items:
        raise _fail(422, "Choose at least one lead to archive.", "no_items")
    problems = []
    for k, item in enumerate(items, 1):
        if not isinstance(item, dict):
            problems.append(f"items[{k}]: expected an object")
            continue
        if item.get("kind") not in ("import", "outreach"):
            problems.append(f"items[{k}].kind: 'import' or 'outreach'")
        if item.get("reason") not in leads.ARCHIVE_REASONS:
            problems.append(f"items[{k}].reason: one of {', '.join(leads.ARCHIVE_REASONS)}")
        if not isinstance(item.get("id"), int) or isinstance(item.get("id"), bool):
            problems.append(f"items[{k}].id: a lead id")
    if problems:
        raise _fail(422, "Nothing was archived: " + "; ".join(problems) + ".", "invalid_items",
                    problems=problems)
    archived, skipped = [], []
    for item in items:
        kind, lead_id, reason = item["kind"], item["id"], item["reason"]
        if kind == "import":
            row = import_store.get_lead(lead_id)
            if row is None:
                skipped.append({"kind": kind, "id": lead_id, "reason": "not_found"})
            elif row.get("archived_at"):
                skipped.append({"kind": kind, "id": lead_id, "reason": "already_archived"})
            else:
                import_store.archive_lead(lead_id, reason)
                archived.append({"kind": kind, "id": lead_id, "reason": reason})
        else:
            lead = store.get_lead(lead_id)
            if lead is None:
                skipped.append({"kind": kind, "id": lead_id, "reason": "not_found"})
            elif lead.get("archived_at"):
                skipped.append({"kind": kind, "id": lead_id, "reason": "already_archived"})
            else:
                archive(lead_id, reason)
                archived.append({"kind": kind, "id": lead_id, "reason": reason})
    print(f"[Outreach] archived {len(archived)} off target leads (confirmed by the operator)")
    return {"archived": archived, "skipped": skipped}


# ---------------------------------------------------------------- queue

def audit_age_problem(audit: dict | None, today: date) -> str | None:
    """The problem when the manual audit is older than
    config.OUTREACH_AUDIT_MAX_AGE_DAYS (or has no readable date), else None.
    Queueing checks it here; the sender checks it again at send time."""
    if not isinstance(audit, dict):
        return None
    try:
        audited = date.fromisoformat(str(audit.get("audited_on") or "")[:10])
    except ValueError:
        return "the audit has no readable date, re-audit before queueing"
    limit = int(getattr(config, "OUTREACH_AUDIT_MAX_AGE_DAYS", 14) or 14)
    age = (today - audited).days
    if age > limit:
        return f"the audit is {age} days old, re-audit before queueing"
    return None


def _contact_address() -> str:
    """The outreach Reply-To shown as the contact in the PDF, "" when the
    outreach mailbox is not set up or would point at a main sending domain."""
    reply_to = (outreach_config.identity().get("reply_to") or "").strip()
    if not reply_to or send_guard.is_main_domain(send_guard.domain_of(reply_to)):
        return ""
    return reply_to


def _check(lead: dict, manual: dict | None, today: date) -> tuple[list[str], list[str], dict | None]:
    """(blockers, missing variables, rendered) for queueing this lead.
    rendered = {"subject", "body", "variant", "day4_subject", "day4_body"}
    when the copy rendered and passed, else None."""
    blockers: list[str] = []
    status = lead.get("status")
    if lead.get("archived_at"):
        blockers.append("The lead is archived (off target).")
    if status not in ("ready", "queued", "needs_research"):
        blockers.append(f"The lead is '{status}'; only a ready lead can be queued.")
    handle = leads.normalise_handle(lead.get("instagram_handle"))
    if not handle:
        blockers.append("No Instagram handle: the lead needs research first.")
    email = (lead.get("email") or "").strip().lower()
    if not email:
        blockers.append("No email address.")
    elif not _EMAIL_RE.match(email):
        blockers.append("The email address is not valid.")
    elif db.is_suppressed(email):
        blockers.append("The email address is on the suppression list.")
    # A shared inbox (info@, help@) is only a warning (owner decision): it can be
    # emailed, greeted "Hi there,"; the lead screen warns that no person may read it.
    if (email and not contact_rules.is_generic_email(email)
            and not (lead.get("contact_name") or "").strip() and not lead.get("allow_no_name")):
        blockers.append("No named contact: find the person to email (tick \"Email without a name\" on the "
                        "lead only if you accept the greeting \"Hi there,\").")
    if email and _already_emailed(lead, email):
        blockers.append("Already emailed: this address has been sent to before (never cold email twice).")
    other = _duplicate(email or None, handle or None, exclude=lead.get("id"))
    if other:
        blockers.append(f"Another active lead has this email or handle (outreach lead {other['id']}).")
    override = bool(lead.get("allow_override"))  # the owner's "send anyway" tick
    if lead.get("industry") not in leads.INDUSTRIES and not override:
        blockers.append("The industry is not on the approved list.")
    if lead.get("geography") not in leads.GEOGRAPHIES or lead.get("geography") == "other":
        blockers.append("The geography is Other, which has no approved copy (India, UAE or UK/Singapore).")
    if lead.get("revenue_band") == "over_50cr" and not override:
        blockers.append("Too big for cold email (over 50 Cr): contact on LinkedIn instead.")
    numbers = leads.effective_numbers(lead, manual)
    score = leads.score(lead, numbers)["score"]
    if score < leads.MIN_SEND_SCORE and not override:
        blockers.append(f"The score is {score}; at least {leads.MIN_SEND_SCORE} is needed.")
    if not _contact_address():
        blockers.append("The outreach mailbox is not set up, so the PDF would have no contact address.")

    if manual is None:
        blockers.append("No manual audit yet (D5: the automatic audit is only a first filter).")
        return blockers, [], None
    if not (manual.get("brand_observation") or "").strip():
        blockers.append("The manual audit has no brand observation.")
    findings = [f for f in manual.get("findings") or [] if isinstance(f, dict) and (f.get("label") or "").strip()]
    for n, f in enumerate(manual.get("findings") or [], 1):
        if isinstance(f, dict) and not ((f.get("why") or "").strip() and (f.get("fix") or "").strip()):
            # D5: the client PDF carries the auditor's own words, never the
            # canned WHY_TEXT / FIX_TEXT of the Social tab's automatic PDF.
            blockers.append(f"Finding {n} needs why and fix (its own text for the client PDF).")
    if len(findings) < outreach_copy.DAY4_MIN_POINTS:
        blockers.append(f"The manual audit has {len(findings)} findings; the day 4 breakdown needs "
                        f"at least {outreach_copy.DAY4_MIN_POINTS} findings.")
    age = audit_age_problem(manual, today)
    if age:
        blockers.append(age[:1].upper() + age[1:] + ".")
    missing = outreach_copy.missing_vars(lead, manual, today)
    if missing:
        blockers.append(f"Missing variables: {', '.join(missing)}.")
    if blockers:
        return blockers, missing, None

    allowed = outreach_copy.allowed_numbers_for(lead, manual, today)
    try:
        subject, body, variant = outreach_copy.render_day1(lead, manual, today)
    except ValueError as e:
        return blockers + [f"Day 1 copy: {e}."], missing, None
    problems = [f"Day 1 copy: {p}." for p in
                outreach_copy.copy_problems(subject, body, allowed=allowed, max_words=outreach_copy.MAX_WORDS)]
    day4_subject = day4_body = ""
    try:
        # Rendered with the PDF line: this is the copy stored for the day 4
        # follow-up; the sequence drops the line at send time when the PDF is
        # not attached (outreach_copy.day4_body_for).
        day4_subject, day4_body = outreach_copy.render_day4(lead, manual, subject, attach_pdf=True)
    except ValueError as e:
        problems.append(f"Day 4 copy: {e}.")
    else:
        problems += [f"Day 4 copy: {p}." for p in outreach_copy.copy_problems(
            day4_subject, day4_body, allowed=allowed, max_words=outreach_copy.MAX_WORDS, numbered_points=True)]
    if problems:
        return blockers + problems, missing, None
    return blockers, missing, {"subject": subject, "body": body, "variant": variant,
                               "day4_subject": day4_subject, "day4_body": day4_body}


def _already_emailed(lead: dict, email: str) -> bool:
    """True when email_history has any send to this address, or the import
    lead this one came from was sent."""
    if db.has_been_emailed(email):
        return True
    if lead.get("source") == "import" and str(lead.get("source_ref") or "").isdigit():
        row = import_store.get_lead(int(lead["source_ref"]))
        if row and row.get("status") == "sent":
            return True
    return False


def queue_blockers(lead_id: int, today: date) -> list[str]:
    """Every reason this lead cannot be queued today (empty list = it can)."""
    lead = _load(lead_id)
    return _check(lead, _manual_audit(lead_id), today)[0]


class ShotsTooLarge(ValueError):
    """The screenshots would make the client PDF too big to attach."""


def _encode_shot(path: str) -> tuple[str, bytes, int, int]:
    """(mime, bytes, width, height) of a stored screenshot as it goes into
    the PDF: anything wider than SHOT_MAX_WIDTH_PX is scaled down, and a
    scaled or large PNG becomes a JPEG at quality SHOT_JPEG_QUALITY."""
    from PIL import Image
    with open(path, "rb") as fh:
        raw = fh.read()
    with Image.open(BytesIO(raw)) as im:
        im.load()
        fmt, (w, h) = im.format, im.size
        if w <= SHOT_MAX_WIDTH_PX and (fmt == "JPEG" or len(raw) <= SHOT_PNG_KEEP_BYTES):
            return ("image/jpeg" if fmt == "JPEG" else "image/png"), raw, w, h
        if w > SHOT_MAX_WIDTH_PX:
            h = max(1, round(h * SHOT_MAX_WIDTH_PX / w))
            w = SHOT_MAX_WIDTH_PX
            im = im.resize((w, h), Image.LANCZOS)
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (255, 255, 255))
            flat.paste(rgba, mask=rgba.split()[3])
            im = flat
        elif im.mode != "RGB":
            im = im.convert("RGB")
        out = BytesIO()
        im.save(out, format="JPEG", quality=SHOT_JPEG_QUALITY, optimize=True)
        return "image/jpeg", out.getvalue(), w, h


def _pdf_shots(lead: dict, manual: dict, issues: list[dict]) -> list[dict]:
    """Attach each finding's screenshots (issue["shots"]) and return the
    unlinked ones, within the PDF's caps, in the order the PDF shows them.
    A caption that fails the copy rules now is dropped (the image stays); a
    file that is missing or unreadable is skipped. Raises ShotsTooLarge when
    the embedded images would pass MAX_PDF_SHOT_BYTES."""
    stored = [s for s in manual.get("screenshots") or [] if isinstance(s, dict) and s.get("file")]
    if not stored:
        return []
    lead_id = int(lead["id"])
    total = 0

    def load(entry: dict) -> dict | None:
        nonlocal total
        path = audits.screenshot_path(lead_id, entry["file"])
        if not path:
            print(f"[Outreach] lead {lead_id}: screenshot {entry['file']} is missing; left out of the PDF")
            return None
        try:
            mime, data, w, h = _encode_shot(path)
        except Exception as e:
            print(f"[Outreach] lead {lead_id}: screenshot {entry['file']} could not be read ({e}); left out")
            return None
        total += len(data)
        if total > MAX_PDF_SHOT_BYTES:
            raise ShotsTooLarge(
                f"The screenshots would make the audit PDF over {MAX_PDF_SHOT_BYTES // (1024 * 1024)} MB; "
                "use fewer or smaller screenshots.")
        caption = str(entry.get("caption") or "")
        if audits.caption_problems(caption, audit=manual, lead=lead):
            print(f"[Outreach] lead {lead_id}: caption of {entry['file']} breaks the copy rules; not printed")
            caption = ""
        return {"src": f"data:{mime};base64," + base64.b64encode(data).decode("ascii"),
                "width": w, "height": h, "caption": audits.rules.normalise(caption)}

    left = social_pdf.MAX_PDF_SHOTS
    for issue in social_pdf.ordered(issues):
        mine = [s for s in stored if s.get("finding") == issue["_n"]]
        shots = []
        for entry in mine:
            if len(shots) >= min(social_pdf.MAX_SHOTS_PER_FINDING, left):
                break
            got = load(entry)
            if got:
                shots.append(got)
        left -= len(shots)
        issue["shots"] = shots
    more = []
    for entry in stored:
        if left <= 0:
            break
        if not isinstance(entry.get("finding"), int) or not any(i["_n"] == entry["finding"] for i in issues):
            got = load(entry)
            if got:
                more.append(got)
                left -= 1
    return more


def _pdf_data(lead: dict, manual: dict) -> dict:
    """The long PDF's input, from the manual audit only. Recorded numbers
    only; numbers.other labels are never rendered (they are not copy
    checked). Screenshots go under their finding with their caption, which
    passed the copy rules at upload and is checked again here."""
    numbers = manual.get("numbers") or {}
    profile = {k: numbers.get(k) for k in ("followers", "following", "posts_count")
               if numbers.get(k) is not None}
    issues = [dict({k: str(f.get(k) or "") for k in ("severity", "label", "detail", "why", "fix")}, _n=n)
              for n, f in enumerate(manual.get("findings") or [], 1) if isinstance(f, dict)]
    more = _pdf_shots(lead, manual, issues)
    for i in issues:
        i.pop("_n", None)
    data = {"mode": "long", "platform": "instagram", "company": outreach_copy.brand_name(lead),
            "handle": leads.normalise_handle(lead.get("instagram_handle")), "profile": profile,
            "issues": issues, "timestamp": str(manual.get("audited_on") or "")}
    if more:
        data["more_shots"] = more
    site = _demo_site_url(lead.get("id"))
    if site:
        data["site_url"] = site
    return data


def _demo_site_url(lead_id) -> str:
    """The public link of the concept website built for this lead, if one was
    published: one line in data/demo-sites/<lead id>.url (https only)."""
    try:
        with open(os.path.join("data", "demo-sites", f"{int(lead_id)}.url"), encoding="utf-8") as fh:
            url = fh.read().strip()
    except (OSError, TypeError, ValueError):
        return ""
    return url if url.startswith("https://") and " " not in url else ""


def _prepare(lead_id: int, today: date) -> dict:
    lead = _load(lead_id)
    manual = _manual_audit(lead_id)
    blockers, missing, rendered = _check(lead, manual, today)
    if blockers or rendered is None:
        if missing:
            raise _fail(409, "This lead cannot be queued: required variables are empty.", "missing_variables",
                        missing=missing, blockers=blockers)
        raise _fail(409, "This lead cannot be queued yet.", "queue_blocked", blockers=blockers)
    ident = outreach_config.identity()
    try:
        data = _pdf_data(lead, manual)
    except ShotsTooLarge as e:
        raise _fail(409, "This lead cannot be queued yet.", "queue_blocked", blockers=[str(e)])
    html = social_pdf.build_long_html(data, sender_name=ident.get("from_name") or "",
                                      sender_email=_contact_address())
    return {"lead": lead, "manual": manual, "rendered": rendered, "html": html}


def _write_pdf(lead_id: int, pdf: bytes) -> tuple[str, str]:
    sha = hashlib.sha256(pdf).hexdigest()
    os.makedirs(PDF_DIR, exist_ok=True)
    path = os.path.join(PDF_DIR, f"{int(lead_id)}-{sha[:12]}.pdf")
    fd, tmp = tempfile.mkstemp(dir=PDF_DIR, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(pdf)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return path, sha


def _commit(prepared: dict, pdf: bytes) -> dict:
    """Store the PDF and set the lead queued, only if neither the lead nor its
    manual audit changed while the PDF rendered."""
    lead, manual = prepared["lead"], prepared["manual"]
    lead_id = lead["id"]
    now_audit = _manual_audit(lead_id) or {}
    if now_audit.get("updated_at") != manual.get("updated_at"):
        raise _fail(409, "The lead or its audit changed while the PDF was built; queue it again.", "lead_changed")
    path, sha = _write_pdf(lead_id, pdf)
    r = prepared["rendered"]
    try:
        # Compare and set on the row as it was read before rendering: same
        # status, same updated_at (microseconds), still not archived.
        changed = store.update_lead(
            lead_id, only_if_status=(lead["status"],), only_if_updated_at=lead.get("updated_at"),
            only_if_active=True, status="queued", subject_1=r["subject"],
            body_1=r["body"], variant_1=r["variant"], pdf_path=path, pdf_sha256=sha,
            subject_2=r["day4_subject"], body_2=r["day4_body"],
            queued_at=store.now_sql(), last_error=None)
    except ValueError as e:
        changed = False
        print(f"[Outreach] queueing lead {lead_id} refused by the store: {e}")
    if not changed:
        remove_stale_pdf(lead_id, path)
        raise _fail(409, "The lead changed while the PDF was built; queue it again.", "lead_changed")
    if lead.get("pdf_path") and lead["pdf_path"] != path:
        remove_stale_pdf(lead_id, lead["pdf_path"])
    print(f"[Outreach] lead {lead_id} queued ({r['variant']})")
    return store.get_lead(lead_id)


async def queue(lead_id: int, today: date) -> dict:
    """Run every gate, render the copy, build and store the client PDF, and
    set the lead queued. Sends nothing."""
    import asyncio
    prepared = await asyncio.to_thread(_prepare, lead_id, today)
    try:
        pdf = await reporting_report.render_pdf(prepared["html"], margin_mm=social_pdf.LONG_MARGIN_MM)
    except Exception as e:
        print(f"[Outreach] PDF for lead {lead_id} failed: {e}")
        raise _fail(500, "The audit PDF could not be created, so the lead was not queued.", "pdf_failed")
    if not pdf:
        raise _fail(500, "The audit PDF came back empty, so the lead was not queued.", "pdf_failed")
    return await asyncio.to_thread(_commit, prepared, pdf)


def pdf_file(lead_id: int) -> str | None:
    """The stored PDF of a lead when it is inside PDF_DIR and still matches
    its sha256, else None."""
    lead = store.get_lead(lead_id)
    if not lead or not lead.get("pdf_path") or not lead.get("pdf_sha256"):
        return None
    real = os.path.realpath(lead["pdf_path"])
    if os.path.dirname(real) != os.path.realpath(PDF_DIR) or not os.path.isfile(real):
        return None
    with open(real, "rb") as fh:
        if hashlib.sha256(fh.read()).hexdigest() != lead["pdf_sha256"]:
            return None
    return real


def meta() -> dict:
    return {
        "industries": dict(leads.INDUSTRIES), "geographies": dict(leads.GEOGRAPHIES),
        "revenue_bands": dict(leads.REVENUE_BANDS), "archive_reasons": dict(leads.ARCHIVE_REASONS),
        "statuses": {s: STATUS_LABELS.get(s, s) for s in leads.STATUSES},
        "min_send_score": leads.MIN_SEND_SCORE,
        "audit_max_age_days": int(getattr(config, "OUTREACH_AUDIT_MAX_AGE_DAYS", 14) or 14),
        # The day 4 preview leaves out the PDF line when the follow-up goes without it.
        "followup_attach_pdf": bool(getattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True)),
        "day4_pdf_line": outreach_copy.DAY4_PDF_LINE,
    }
