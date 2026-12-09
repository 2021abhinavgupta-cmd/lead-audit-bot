"""
Day 1 batch sender (Task 8): the only place a cold first touch goes out.

One batch at a time, one geography per batch (owner brief: never mix
geographies), at most the weekly and daily remaining, paced with a random
OUTREACH_SEND_GAP_MIN_S to OUTREACH_SEND_GAP_MAX_S gap between two sends
(none after the last; the minimum never goes below 30 s). The
importer/audit_runner.py pattern: one module level asyncio.Task, progress in a
module dict, cancel stops before the next send.

One batch at a time across processes too: the running batch holds a lease in
its outreach_batches row (heartbeat_at, refreshed every few seconds while it
runs and after each send). Another process refuses to start a batch while a
lease is fresher than OUTREACH_BATCH_LEASE_S, and never settles a live
batch's leads.

Right before EVERY send, _send_one runs every gate again on the lead as it is
now (not as it was when the batch started): still queued, not archived and
still in the batch's geography, no genuine reply on record
(-> replied_manual), not suppressed (-> unsubscribed), every queue blocker of
outreach.service (audit age, already emailed, duplicate active lead, score,
industry, geography, mailbox), the copy rules on the exact stored subject and
body that will go out, the variant and the stored PDF. Then the send guard
(pause, outreach sender, caps). Only then is the lead claimed (compare and set
queued -> sending_1 on the row as checked, same geography), and only a claimed
lead reaches the transport, so it can never be sent twice.

Outcomes of one send:
- sent: email_history row (variant, real Message-ID, the real sender
  address), lead sent_1 with touch1_* and touch2_due_at (10:00 IST on day 4).
- guard refusal (paused 423, caps 429, sender 409): lead back to queued, the
  batch stops, the rest stay queued.
- transport error: lead failed with the error. Retrying is the owner's call
  (retry_failed re-runs every check and queues it again; never automatic).
  Unless the error is a known definite non delivery (smtp_sender's
  NotDeliveredError: refused recipient, login, TLS, an explicit 5xx before
  the data), the lead keeps reached_transport and a retry needs the owner to
  confirm the Sent folder has nothing.
- delivery unknown (the SMTP connection dropped during or after DATA): never
  retried. A History row flagged delivery_status "unknown" is written so the
  caps and reply matching see it, the lead goes to check_delivery (manual
  check, not retryable) and the batch stops.

Nothing here runs on a timer: a batch starts only from POST /api/outreach/batches.
"""
import asyncio
import json
import random
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from emailer import send_guard
from emailer.smtp_sender import DeliveryUnknownError, NotDeliveredError
from outreach import leads, service, store
from outreach import copy as outreach_copy
from storage import db

IST = ZoneInfo("Asia/Kolkata")
_SQL_TIME = "%Y-%m-%d %H:%M:%S"
_STAMP = "%Y-%m-%d %H:%M:%S.%f"
_ERROR_MAX = 500
# The gap can be configured, but never turned off.
MIN_GAP_FLOOR_S = 30

INTERRUPTED_ERROR = "Interrupted while sending. Check History before retrying."
INTERRUPTED_SENT_ERROR = (
    "Interrupted while sending, and History already has a send to this address, so the day 1 "
    "email may have been delivered. Check the outreach mailbox's Sent folder. It is never sent "
    "again automatically."
)
# Plain transport failures in a row before the batch stops (a bad password
# would otherwise fail every lead of the batch one by one).
MAX_CONSECUTIVE_FAILURES = 2
# Stops where the lead they happened on was sent or may have been: it left
# the queue for check_delivery.
_CHECK_DELIVERY_STOPS = ("delivery_unknown", "history_failed")
# A heartbeat stamped further ahead than this (another machine's clock, a
# bad write) is not trusted as a live lease: it would block every batch for
# as long as the clock is ahead.
FUTURE_HEARTBEAT_SLACK_S = 60
# Statuses a sent (or maybe sent) lead may have been settled to by another
# process while this one was still at work; the send's own result wins.
_SETTLED_ELSEWHERE = ("failed", "check_delivery")

_task: asyncio.Task | None = None
_running = False
_cancel = False
_sleeping = False
_lease_lost = False


def _blank_progress() -> dict:
    return {"batch_id": None, "geography": None, "total": 0, "sent": 0, "failed": 0, "skipped": 0,
            "pending": 0, "current": None, "next_send_at": None, "stopped": None, "message": None,
            "check_delivery": [], "in_flight": [], "results": []}


_progress = _blank_progress()


def _reset_for_tests() -> None:
    global _task, _running, _cancel, _sleeping, _lease_lost
    _task, _running, _cancel, _sleeping, _lease_lost = None, False, False, False, False
    _progress.clear()
    _progress.update(_blank_progress())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _today() -> date:
    """The sending day in India (audit age and copy dates are IST dates)."""
    return _now().astimezone(IST).date()


def _utc_naive(when: datetime) -> datetime:
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    return when


def _sql(when: datetime) -> str:
    return _utc_naive(when).strftime(_SQL_TIME)


def _stamp(when: datetime | None = None) -> str:
    """UTC with microseconds, the same form as outreach_leads.updated_at."""
    return _utc_naive(when or _now()).strftime(_STAMP)


def _err(text) -> str:
    return str(text or "")[:_ERROR_MAX]


def _fail(status_code: int, message: str, code: str, **extra) -> service.FlowError:
    return service.FlowError(status_code, {"message": message, "code": code, **extra})


def touch2_due_at(sent_at: datetime) -> str:
    """10:00 IST on day 4, day 1 being the IST date of the send, as naive UTC
    ("YYYY-MM-DD HH:MM:SS"). Weekend handling is the follow-up engine's job."""
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=timezone.utc)
    day4 = sent_at.astimezone(IST).date() + timedelta(days=3)
    return _sql(datetime.combine(day4, time(10, 0), tzinfo=IST))


def _gap_bounds() -> tuple[float, float]:
    low = max(MIN_GAP_FLOOR_S, int(getattr(config, "OUTREACH_SEND_GAP_MIN_S", 60) or 0))
    high = max(low, int(getattr(config, "OUTREACH_SEND_GAP_MAX_S", 240) or 0))
    return low, high


# ---------------------------------------------------------------- lease

def _lease_s() -> int:
    return max(60, int(getattr(config, "OUTREACH_BATCH_LEASE_S", 300) or 300))


def _heartbeat_every() -> float:
    return max(1.0, min(30.0, _lease_s() / 3))


def _lease_cutoff() -> str:
    """A heartbeat or claim older than this is stale (its process is gone)."""
    return _stamp(_now() - timedelta(seconds=_lease_s()))


def _future_limit() -> str:
    """A heartbeat later than this is clamped to stale (a clock far ahead)."""
    return _stamp(_now() + timedelta(seconds=FUTURE_HEARTBEAT_SLACK_S))


_LIVE_SQL = "status = 'running' AND heartbeat_at IS NOT NULL AND heartbeat_at > ? AND heartbeat_at <= ?"
_STALE_SQL = "status = 'running' AND (heartbeat_at IS NULL OR heartbeat_at <= ? OR heartbeat_at > ?)"


def _live_batch_ids(conn) -> set[int]:
    rows = conn.execute(f"SELECT id FROM outreach_batches WHERE {_LIVE_SQL}",
                        (_lease_cutoff(), _future_limit())).fetchall()
    return {r[0] for r in rows}


def _parse_stamp(value) -> datetime | None:
    text = str(value or "")
    for fmt in (_STAMP, _SQL_TIME):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _live_lease_until(conn) -> datetime | None:
    """When the latest live lease expires (its heartbeat + the lease), UTC."""
    row = conn.execute(f"SELECT MAX(heartbeat_at) FROM outreach_batches WHERE {_LIVE_SQL}",
                       (_lease_cutoff(), _future_limit())).fetchone()
    beat = _parse_stamp(row[0]) if row else None
    return beat + timedelta(seconds=_lease_s()) if beat else None


def _heartbeat(batch_id: int) -> int:
    """Refresh this batch's lease. Returns the number of rows updated: 0 means
    the batch is no longer running (another process marked it interrupted
    after a stale heartbeat), so this process lost the lease and must stop."""
    conn = store._connect()
    try:
        changed = conn.execute("UPDATE outreach_batches SET heartbeat_at = ? WHERE id = ? AND status = 'running'",
                               (_stamp(), batch_id)).rowcount
        conn.commit()
        return changed
    finally:
        conn.close()


def lease_held(batch_id: int) -> bool:
    """True while this batch's row is still running, i.e. no other process
    took the lease away. Checked again right before every send."""
    conn = store._connect()
    try:
        row = conn.execute("SELECT status FROM outreach_batches WHERE id = ?", (batch_id,)).fetchone()
    finally:
        conn.close()
    return bool(row) and row[0] == "running"


def _on_lease_lost(batch_id: int) -> None:
    """Stop the running batch before any further send (a gap ends now)."""
    global _cancel, _lease_lost
    if not _running or _progress.get("batch_id") != batch_id:
        return
    _lease_lost = True
    _cancel = True
    print(f"[Outreach] batch {batch_id} lost its lease (marked interrupted elsewhere); stopping before the next send")
    if _sleeping and _task is not None and not _task.done():
        _task.cancel()


async def _beat(batch_id: int) -> None:
    """Keep this batch's lease fresh while it runs (gaps last up to minutes).
    A heartbeat that updates nothing means the lease was lost: stop."""
    while True:
        await asyncio.sleep(_heartbeat_every())
        try:
            if await asyncio.to_thread(_heartbeat, batch_id) == 0:
                _on_lease_lost(batch_id)
                return
        except Exception as e:
            print(f"[Outreach] batch {batch_id} heartbeat failed: {e}")


def _batch_running_error(until: datetime | None = None) -> service.FlowError:
    if until is None:
        return _fail(409, "A batch is already sending. Wait for it to finish or cancel it.", "batch_running")
    when = until.astimezone(IST).strftime("%H:%M:%S IST on %d %b")
    return _fail(409, "A batch is already sending (in this or another app process). Wait for it to finish or "
                      f"cancel it. If that process has stopped, its lease expires at {when} and a new batch can "
                      "start then.", "batch_running", lease_expires_at=until.isoformat())


def _live_lease_error(conn) -> service.FlowError:
    return _batch_running_error(_live_lease_until(conn))


# ---------------------------------------------------------------- send time gates

def send_problems(lead: dict, today: date) -> list[str]:
    """Every reason this queued lead may not get its day 1 email now (empty =
    it may). Day 1 only: the "already emailed" check exempts nothing, because
    nothing has been sent to this lead yet; a later touch on the same lead
    must exempt its own day 1 row explicitly (db.has_been_emailed's
    exclude_history_ids)."""
    manual = service._manual_audit(lead["id"])
    blockers, _missing, _rendered = service._check(lead, manual, today)
    problems = list(blockers)
    subject, body = lead.get("subject_1") or "", lead.get("body_1") or ""
    if not subject.strip() or not body.strip():
        problems.append("No rendered day 1 copy: queue the lead again.")
    else:
        allowed = outreach_copy.allowed_numbers_for(lead, manual, today) if manual else set()
        problems += [f"Day 1 copy: {p}." for p in outreach_copy.copy_problems(
            subject, body, allowed=allowed, max_words=outreach_copy.MAX_WORDS)]
    try:
        expected = outreach_copy.variant_for(lead.get("geography"))
    except ValueError:
        expected = None
    if not expected or lead.get("variant_1") != expected:
        problems.append("The stored copy variant does not match the lead's geography: queue it again.")
    if not service.pdf_file(lead["id"]):
        problems.append("The audit PDF is missing or changed: queue the lead again.")
    return problems


# ---------------------------------------------------------------- one send

def _log(lead: dict, sender, subject: str, body: str, message_id: str, delivery_status: str = "") -> int:
    return db.log_email(
        lead.get("company") or "", lead.get("website") or "", (lead.get("email") or "").strip().lower(),
        sender.from_email, subject, body, message_id=message_id or "", variant=lead.get("variant_1") or "",
        sector=lead.get("industry") or "", delivery_status=delivery_status)


def _log_with_retry(lead: dict, sender, subject: str, body: str, message_id: str,
                    delivery_status: str = "") -> tuple[int | None, Exception | None]:
    """(history id, None), or (None, the last error) after two failed writes."""
    last_error = None
    for _attempt in range(2):
        try:
            return _log(lead, sender, subject, body, message_id, delivery_status), None
        except Exception as e:
            last_error = e
    return None, last_error


def _send_one(lead_id: int, batch_id: int, sender, geography: str | None = None) -> str:
    """Re-check, claim, send and record one lead. Returns "sent",
    "skipped:<reason>", "failed:<error>" or "stopped:<code>" (the batch must
    stop). `geography` is the batch's: a lead moved to another geography
    since the batch started is skipped. Blocking: the runner calls it through
    asyncio.to_thread."""
    lead = store.get_lead(lead_id)
    if lead is None:
        return "skipped:not_found"
    if lead.get("status") != "queued":
        return "skipped:not_queued"
    if lead.get("archived_at"):
        return "skipped:archived"
    if geography is not None and lead.get("geography") != geography:
        store.update_lead(lead_id, only_if_status=("queued",),
                          last_error=f"Not sent in batch {batch_id}: the lead is no longer in its geography "
                                     f"({geography}). Send it in a batch of its own geography.")
        print(f"[Outreach] lead {lead_id} moved out of the batch geography {geography}; not sent")
        return "skipped:geography"
    email = (lead.get("email") or "").strip().lower()

    if email and db.has_genuine_reply_from(email):
        store.update_lead(lead_id, only_if_status=("queued",), status="replied_manual",
                          replied_at=_sql(_now()), last_error=None)
        print(f"[Outreach] lead {lead_id} replied before its day 1; not sent (Replied - Manual)")
        return "skipped:replied"
    if email and db.is_suppressed(email):
        store.update_lead(lead_id, only_if_status=("queued",), status="unsubscribed",
                          last_error="On the suppression list, so day 1 was not sent.")
        print(f"[Outreach] lead {lead_id} is suppressed; not sent")
        return "skipped:suppressed"
    problems = send_problems(lead, _today())
    if problems:
        store.update_lead(lead_id, only_if_status=("queued",),
                          last_error=_err("Not sent: " + " ".join(problems)))
        print(f"[Outreach] lead {lead_id} not sent: {' '.join(problems)}")
        return "skipped:blocked"

    reply_to = getattr(sender, "reply_to", None)
    try:
        send_guard.check(sender.from_email, email, kind="first_touch", reply_to=reply_to)
    except send_guard.SendRefused as e:
        print(f"[Outreach] batch {batch_id} stopped before lead {lead_id}: {e.message}")
        return f"stopped:{e.code}"

    # Claim: only the row exactly as checked above (same updated_at), still
    # queued, active and in the checked geography. reached_transport is set
    # here, right before the transport call, and cleared only when it is
    # certain that nothing was delivered.
    if not store.update_lead(lead_id, only_if_status=("queued",), only_if_updated_at=lead.get("updated_at"),
                             only_if_active=True, only_if_geography=lead.get("geography"),
                             status="sending_1", batch_id=batch_id, reached_transport=True):
        return "skipped:changed"

    subject, body = lead["subject_1"], lead["body_1"]
    pdf_path = pdf_name = None
    if getattr(config, "OUTREACH_DAY1_ATTACH_PDF", True):
        pdf_path = service.pdf_file(lead_id)
        if not pdf_path:
            # The text says the PDF is attached: never send it without the file.
            store.update_lead(lead_id, only_if_status=("sending_1",), status="queued", reached_transport=False,
                              last_error=_err("Not sent: the audit PDF is missing. Press Make emails again."))
            print(f"[Outreach] lead {lead_id} not sent: its PDF is missing")
            return "skipped:blocked"
        from outreach import sequence
        pdf_name = sequence._pdf_name(lead)
    try:
        message_id = sender.send_email(email, subject, body, pdf_path=pdf_path, pdf_name=pdf_name,
                                       send_kind="first_touch")
    except send_guard.SendRefused as e:
        # Raised before the transport (or before a retry of a transient
        # failure that delivered nothing): put the lead back.
        store.update_lead(lead_id, only_if_status=("sending_1",), status="queued", reached_transport=False)
        print(f"[Outreach] batch {batch_id} stopped at lead {lead_id}: {e.message}")
        return f"stopped:{e.code}"
    except DeliveryUnknownError as e:
        return _delivery_unknown(lead, sender, subject, body, e)
    except NotDeliveredError as e:
        error = _err(str(e) or type(e).__name__)
        store.update_lead(lead_id, only_if_status=("sending_1",), status="failed", last_error=error,
                          reached_transport=False)
        print(f"[Outreach] day 1 to lead {lead_id} not delivered: {error}")
        return f"failed:{error}"
    except Exception as e:
        # Not known to be a non delivery (an SES or provider error after the
        # hand over): reached_transport stays, a retry needs confirmation.
        error = _err(str(e) or type(e).__name__)
        store.update_lead(lead_id, only_if_status=("sending_1",), status="failed", last_error=error)
        print(f"[Outreach] day 1 to lead {lead_id} failed: {error}")
        return f"failed:{error}"
    if not message_id:
        # BaseSender's last moment suppression check: nothing was sent.
        store.update_lead(lead_id, only_if_status=("sending_1",), status="unsubscribed", reached_transport=False,
                          last_error="On the suppression list, so day 1 was not sent.")
        return "skipped:suppressed"
    return _record_sent(lead, batch_id, sender, subject, body, message_id)


def _delivery_unknown(lead: dict, sender, subject: str, body: str, e: Exception) -> str:
    """Logged as a send (flagged), the lead parked for a manual check, the
    batch stopped. Never retried: a retry could deliver it twice."""
    lead_id = lead["id"]
    message_id = getattr(e, "message_id", "") or ""
    history_id, log_error = _log_with_retry(lead, sender, subject, body, message_id, delivery_status="unknown")
    if history_id is None:
        print(f"[Outreach] WARNING: could not log the delivery unknown send to lead {lead_id}: {log_error}")
    # Also from failed / check_delivery: another process may have settled the
    # lead meanwhile, and this send may have been delivered.
    store.update_lead(lead_id, only_if_status=("sending_1",) + _SETTLED_ELSEWHERE, status="check_delivery",
                      touch1_message_id=message_id or None, touch1_history_id=history_id,
                      last_error=_err(str(e)))
    print(f"[Outreach] DELIVERY UNKNOWN for lead {lead_id} ({lead.get('email')}), from {sender.from_email}: "
          f"{e}. Check the outreach mailbox's Sent folder; it will not be sent again.")
    return "stopped:delivery_unknown"


def _record_sent(lead: dict, batch_id: int, sender, subject: str, body: str, message_id: str) -> str:
    lead_id = lead["id"]
    sent_at = _now()
    history_id, log_error = _log_with_retry(lead, sender, subject, body, message_id)
    if history_id is None:
        # It was sent, but neither the caps nor the "never twice" check can
        # see it: park it for the owner and stop the batch.
        store.update_lead(lead_id, only_if_status=("sending_1",) + _SETTLED_ELSEWHERE, status="check_delivery",
                          touch1_message_id=message_id, touch1_sent_at=_sql(sent_at),
                          last_error=_err(f"Sent (Message-ID {message_id}) but the History row could not be "
                                          f"written ({log_error}). Do not resend; add it to History by hand."))
        print(f"[Outreach] WARNING: lead {lead_id} was sent but History could not be written: {log_error}")
        return "stopped:history_failed"
    fields = dict(status="sent_1", touch1_sent_at=_sql(sent_at), touch1_message_id=message_id,
                  touch1_history_id=history_id, touch2_due_at=touch2_due_at(sent_at), batch_id=batch_id,
                  last_error=None)
    updated = store.update_lead(lead_id, only_if_status=("sending_1",), **fields)
    if not updated:
        # Settled by another process (a stale lease sweep) while this send was
        # in flight: it was sent, so it ends sent_1 with its touch1 fields.
        updated = store.update_lead(lead_id, only_if_status=_SETTLED_ELSEWHERE, **fields)
        if updated:
            print(f"[Outreach] lead {lead_id} was settled elsewhere during its send; recorded as sent_1")
    if not updated:
        print(f"[Outreach] WARNING: lead {lead_id} was sent (History {history_id}) but is no longer sending_1")
    print(f"[Outreach] day 1 sent to {lead.get('email')} from {sender.from_email} "
          f"({lead.get('variant_1')}, lead {lead_id}, batch {batch_id})")
    return "sent"


# ---------------------------------------------------------------- interrupted sends

def _settle_interrupted(lead: dict) -> bool:
    """A lead left in sending_1 by a process that is gone (or an unexpected
    error mid send). If anything says the send may have happened (a History
    row to the address, a recorded Message-ID) it goes to check_delivery and
    is never resent; otherwise failed with INTERRUPTED_ERROR (a retry then
    needs the owner to confirm the Sent folder has nothing). Compare and set
    on the row as read, so a lead a live process just touched is left alone."""
    email = (lead.get("email") or "").strip().lower()
    maybe_sent = bool(lead.get("touch1_message_id") or lead.get("touch1_history_id")
                      or (email and db.has_been_emailed(email)))
    if maybe_sent:
        return store.update_lead(lead["id"], only_if_status=("sending_1",), only_if_updated_at=lead.get("updated_at"),
                                 status="check_delivery", last_error=INTERRUPTED_SENT_ERROR)
    return store.update_lead(lead["id"], only_if_status=("sending_1",), only_if_updated_at=lead.get("updated_at"),
                             status="failed", last_error=INTERRUPTED_ERROR)


INTERRUPTED_FOLLOWUP_ERROR = ("Interrupted while sending the day 4 follow-up, after it was claimed, so it may "
                              "have reached the mail server. Check the outreach mailbox's Sent folder; it is "
                              "never sent again automatically.")
INTERRUPTED_FOLLOWUP_SENT_ERROR = ("Interrupted while sending the day 4 follow-up, and History already has a "
                                   "follow-up to this address, so it may have been delivered. It is never sent "
                                   "again automatically.")


def _settle_interrupted_followup(lead: dict) -> bool:
    """A lead left in sending_2 by a gone process: always check_delivery (a
    claimed follow-up may have been handed to the transport even when no
    History row was written), with a message saying whether History shows a
    send. Never sent again."""
    email = (lead.get("email") or "").strip().lower()
    maybe_sent = bool(lead.get("touch2_history_id") or (
        email and db.has_been_emailed(email, exclude_history_ids=[lead.get("touch1_history_id")])))
    status, error = "check_delivery", (INTERRUPTED_FOLLOWUP_SENT_ERROR if maybe_sent else INTERRUPTED_FOLLOWUP_ERROR)
    return store.update_lead(lead["id"], only_if_status=("sending_2",), only_if_updated_at=lead.get("updated_at"),
                             status=status, last_error=error)


def reset_interrupted() -> int:
    """Settle what a gone process left behind (run at app start and on every
    batch start and progress call). A lead in sending_1 is settled only when
    its claim is older than the lease AND its batch holds no live lease; a
    running batch whose heartbeat is stale is marked interrupted. A live
    batch (this process's or another's) is never touched. Never re-queues
    anything. Returns the number of leads settled."""
    own = _progress.get("batch_id") if _running else None
    conn = store._connect()
    try:
        live = _live_batch_ids(conn)
        cutoff = _lease_cutoff()
        future = _future_limit()
        stale_batches = [r[0] for r in conn.execute(
            f"SELECT id FROM outreach_batches WHERE {_STALE_SQL}", (cutoff, future)).fetchall()]
    finally:
        conn.close()
    if own is not None:
        live.add(own)
    changed = 0
    for lead in store.list_leads(status="sending_1", include_archived=True):
        if lead.get("batch_id") in live:
            continue
        if str(lead.get("updated_at") or "") > cutoff:
            continue  # claimed moments ago: its sender may still be at work
        if _settle_interrupted(lead):
            changed += 1
            print(f"[Outreach] lead {lead['id']} was interrupted while sending; check History before retrying")
    # A follow-up (touch 2) left mid send. The follow-up run holds a lease
    # row of its own, so while any lease is live nothing is settled.
    if not live:
        for lead in store.list_leads(status="sending_2", include_archived=True):
            if str(lead.get("updated_at") or "") > cutoff:
                continue
            if _settle_interrupted_followup(lead):
                changed += 1
                print(f"[Outreach] lead {lead['id']} was interrupted while sending its follow-up; never resent")
    stale_batches = [b for b in stale_batches if b != own]
    if stale_batches:
        conn = store._connect()
        try:
            conn.execute(
                f"UPDATE outreach_batches SET status = 'interrupted', error = ? WHERE {_STALE_SQL} "
                f"AND id IN ({', '.join('?' * len(stale_batches))})",
                ("The app stopped while this batch was sending.", cutoff, future, *stale_batches))
            conn.commit()
        finally:
            conn.close()
    return changed


# ---------------------------------------------------------------- batches

def _create_batch(geography: str, ids: list[int]) -> int:
    """Insert the batch row holding a fresh lease, unless another live lease
    exists (checked in the same write transaction: two processes starting at
    once cannot both win)."""
    conn = store._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if _live_batch_ids(conn):
            error = _live_lease_error(conn)
            conn.rollback()
            raise error
        cur = conn.execute("INSERT INTO outreach_batches (geography, lead_ids_json, status, heartbeat_at) "
                           "VALUES (?, ?, 'running', ?)", (geography, json.dumps(ids), _stamp()))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _finish_batch(batch_id: int, status: str, error: str | None) -> None:
    conn = store._connect()
    try:
        conn.execute("UPDATE outreach_batches SET status = ?, sent_count = ?, failed_count = ?, error = ?, "
                     "heartbeat_at = ? WHERE id = ?",
                     (status, _progress["sent"], _progress["failed"], error, _stamp(), batch_id))
        conn.commit()
    finally:
        conn.close()


def _validate(lead_ids, sender) -> tuple[list[int], str]:
    reset_interrupted()
    conn = store._connect()
    try:
        if _live_batch_ids(conn):
            raise _live_lease_error(conn)
    finally:
        conn.close()
    ids: list[int] = []
    for raw in lead_ids or []:
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise _fail(422, "lead_ids must be outreach lead ids.", "invalid_ids")
        if raw not in ids:
            ids.append(raw)
    if not ids:
        raise _fail(422, "Choose at least one queued lead.", "no_leads")
    rows = [(i, store.get_lead(i)) for i in ids]
    not_queued = [i for i, lead in rows if lead is None or lead.get("status") != "queued" or lead.get("archived_at")]
    if not_queued:
        raise _fail(409, "Only queued, not archived leads can be sent: "
                         f"{', '.join(str(i) for i in not_queued)} are not.", "not_queued", ids=not_queued)
    geographies = sorted({lead.get("geography") for _, lead in rows})
    if len(geographies) != 1:
        raise _fail(409, "A batch is one geography only (never mixed): "
                         f"this one has {', '.join(map(str, geographies))}.", "mixed_geography",
                    geographies=geographies)
    weekly = send_guard.weekly_usage()
    if len(ids) > weekly["remaining"]:
        raise _fail(429, f"This batch has {len(ids)} leads but only {weekly['remaining']} sends are left "
                         f"this week ({weekly['sent']} of {weekly['cap']}).", "weekly_cap",
                    remaining=weekly["remaining"])
    daily = send_guard.daily_usage()
    if len(ids) > daily["remaining"]:
        raise _fail(429, f"This batch has {len(ids)} leads but only {daily['remaining']} sends are left "
                         f"in the last 24 hours ({daily['sent']} of {daily['limit']}).", "daily_cap",
                    remaining=daily["remaining"])
    # Keep room for the day 4 follow-ups that can still go out this cap week
    # (outreach/sequence.day1_capacity); the follow-ups are never held back.
    from outreach import sequence   # imported here: sequence imports this module
    capacity = sequence.day1_capacity()
    if len(ids) > capacity["day1_remaining"]:
        raise _fail(429, f"This batch has {len(ids)} leads but only {capacity['day1_remaining']} day 1 sends "
                         f"are free: {capacity['followup_reserve']} of the "
                         f"{min(capacity['weekly_remaining'], capacity['daily_remaining'])} sends left are held "
                         "back for follow-ups due this week.", "followup_reserve",
                    requested=len(ids), **capacity)
    first_email = (rows[0][1].get("email") or "").strip().lower()
    try:
        send_guard.check(sender.from_email, first_email, kind="first_touch",
                         reply_to=getattr(sender, "reply_to", None))
    except send_guard.SendRefused as e:
        raise service.FlowError(e.http_status, e.to_detail())
    return ids, geographies[0]


async def start_batch(lead_ids: list[int], *, sender=None, sleep=asyncio.sleep, rng=random.uniform) -> dict:
    """Check the batch (no other live batch in any process, all queued and
    active, one geography, within the weekly and daily remaining, the guard
    allows sending) and start the one background run. Raises FlowError: 409
    batch_running / not_queued / mixed_geography, 429 weekly_cap / daily_cap,
    the guard's 423 / 409. Call from the event loop."""
    global _task, _running, _cancel, _lease_lost
    if _running:
        raise _batch_running_error()
    _running = True  # reserved before the first await, so a second start is refused
    try:
        if sender is None:
            from emailer import get_sender
            sender = await asyncio.to_thread(get_sender)
        ids, geography = await asyncio.to_thread(_validate, lead_ids, sender)
        batch_id = await asyncio.to_thread(_create_batch, geography, ids)
    except BaseException:
        _running = False
        raise
    _cancel = _lease_lost = False
    _progress.clear()
    _progress.update(_blank_progress(), batch_id=batch_id, geography=geography, total=len(ids), pending=len(ids))
    print(f"[Outreach] batch {batch_id} started: {len(ids)} {geography} leads from {sender.from_email}")
    _task = asyncio.get_running_loop().create_task(_run(batch_id, geography, ids, sender, sleep, rng))
    return {"started": True, "batch_id": batch_id}


async def _gap(sleep, rng) -> bool:
    """Wait one random gap. False when cancel() was pressed meanwhile."""
    global _sleeping
    low, high = _gap_bounds()
    delay = min(max(float(rng(low, high)), low), high)
    _progress["next_send_at"] = (_now() + timedelta(seconds=delay)).isoformat()
    _sleeping = True
    try:
        await sleep(delay)
    except asyncio.CancelledError:
        if not _cancel:
            raise
        task = asyncio.current_task()
        if task is not None:
            task.uncancel()
    finally:
        _sleeping = False
        _progress["next_send_at"] = None
    return not _cancel


async def _after_crash(lead_id: int) -> str | None:
    """The lead's status after an unexpected error in _send_one: a lead left
    in sending_1 is settled (it may have reached the transport)."""
    fresh = await asyncio.to_thread(store.get_lead, lead_id)
    if fresh and fresh.get("status") == "sending_1":
        await asyncio.to_thread(_settle_interrupted, fresh)
        fresh = await asyncio.to_thread(store.get_lead, lead_id)
    return (fresh or {}).get("status")


def _count_final(lead_id: int, status: str | None) -> None:
    """Count a lead whose outcome was a stop or a crash by the status it
    really has now, instead of assuming it is still queued."""
    if status == "queued":
        return  # still pending
    _progress["pending"] -= 1
    if status == "sent_1":
        _progress["sent"] += 1
    elif status == "failed":
        _progress["failed"] += 1
    elif status == "check_delivery":
        _progress["check_delivery"].append(lead_id)
    elif status == "sending_1":
        _progress["in_flight"].append(lead_id)
    else:  # unsubscribed, replied_manual, ready (unqueued), gone
        _progress["skipped"] += 1


async def _run(batch_id: int, geography: str, ids: list[int], sender, sleep, rng) -> None:
    global _running
    status, error = "done", None
    consecutive_failures = 0
    gap_due = False
    attempted: set[int] = set()
    beat = asyncio.get_running_loop().create_task(_beat(batch_id))
    try:
        for lead_id in ids:
            if _cancel:
                status = "cancelled"
                break
            if gap_due:
                if not await _gap(sleep, rng):
                    status = "cancelled"
                    break
                gap_due = False  # due again only after the next transport attempt
            lead = await asyncio.to_thread(store.get_lead, lead_id) or {}
            _progress["current"] = lead.get("company") or lead.get("email")
            if _cancel:  # pressed while the lead was being read
                status = "cancelled"
                break
            # Right before every send: this process must still hold the lease.
            if not await asyncio.to_thread(lease_held, batch_id):
                _on_lease_lost(batch_id)
                status = "cancelled"
                break
            attempted.add(lead_id)
            crashed = False
            try:
                outcome = await asyncio.to_thread(_send_one, lead_id, batch_id, sender, geography)
            except Exception as e:
                print(f"[Outreach] batch {batch_id}: lead {lead_id} crashed the sender: {type(e).__name__}: {e}")
                outcome, crashed = "stopped:error", True
            try:
                if await asyncio.to_thread(_heartbeat, batch_id) == 0:
                    _on_lease_lost(batch_id)
            except Exception as e:
                print(f"[Outreach] batch {batch_id} heartbeat failed: {e}")
            kind, _, detail = outcome.partition(":")
            _progress["results"].append({"lead_id": lead_id, "outcome": outcome})
            if kind == "sent":
                _progress["sent"] += 1
                _progress["pending"] -= 1
                consecutive_failures, gap_due = 0, True
            elif kind == "failed":
                _progress["failed"] += 1
                _progress["pending"] -= 1
                consecutive_failures, gap_due = consecutive_failures + 1, True
            elif kind == "skipped":
                _progress["skipped"] += 1
                _progress["pending"] -= 1
            else:
                # A stop: count the lead by what it really is now.
                final = await _after_crash(lead_id) if crashed else \
                    ((await asyncio.to_thread(store.get_lead, lead_id)) or {}).get("status")
                _count_final(lead_id, final)
            if kind == "stopped":
                status, error = "stopped", detail
                break
            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                status, error = "stopped", "repeated_failures"
                break
    except asyncio.CancelledError:
        status, error = "stopped", "app_shutdown"
        raise
    except Exception as e:
        status, error = "stopped", _err(f"{type(e).__name__}: {e}")
        print(f"[Outreach] batch {batch_id} stopped by an error: {error}")
    finally:
        beat.cancel()
        if _lease_lost and status in ("done", "cancelled"):
            status, error = "stopped", "lease_lost"
        try:
            _recount_unattempted([i for i in ids if i not in attempted])
        except Exception as e:
            print(f"[Outreach] batch {batch_id}: could not recount the leads not sent: {e}")
        _progress["current"] = None
        _progress["next_send_at"] = None
        _progress["stopped"] = "cancelled" if status == "cancelled" else error
        _progress["message"] = _stop_message(_progress["stopped"]) if _progress["stopped"] else None
        try:
            _finish_batch(batch_id, status, error)
        except Exception as e:
            print(f"[Outreach] could not record the end of batch {batch_id}: {e}")
        print(f"[Outreach] batch {batch_id} {status}: {_progress['sent']} sent, {_progress['failed']} failed, "
              f"{_progress['skipped']} skipped" + (f" ({error})" if error else ""))
        _running = False


def _recount_unattempted(lead_ids: list[int]) -> None:
    """pending = the leads never attempted that are really still queued (one
    may have been unqueued, archived or sent elsewhere meanwhile)."""
    still_queued = 0
    for lead_id in lead_ids:
        lead = store.get_lead(lead_id) or {}
        if lead.get("status") == "queued":
            still_queued += 1
        else:
            _progress["skipped"] += 1
    attempted_pending = _progress["pending"] - len(lead_ids)
    _progress["pending"] = max(0, attempted_pending) + still_queued


_STOP_MESSAGES = {
    "cancelled": "Cancelled.",
    "sending_paused": "Sending was paused.",
    "weekly_cap": "The weekly cap was reached.",
    "daily_cap": "The daily limit was reached.",
    "delivery_unknown": "Delivery unknown for one lead (see Check delivery): check the outreach mailbox's Sent "
                        "folder. The batch stopped.",
    "history_failed": "A lead was sent but History could not be written. The batch stopped.",
    "repeated_failures": "Sends kept failing, so the batch stopped. Check the error on the failed leads.",
    "lease_lost": "Another app process took over this batch's lease (it looked stopped), so this batch stopped "
                  "before the next send.",
    "error": "An unexpected error stopped the batch.",
}


def _stop_message(reason: str | None) -> str | None:
    """The stop reason plus what really happened to the leads: how many are
    still queued (only when some are), and any left mid send."""
    if not reason:
        return None
    parts = [_STOP_MESSAGES.get(reason) or "The batch stopped."]
    pending = _progress.get("pending") or 0
    if pending == 1:
        parts.append("1 lead not sent yet is still queued.")
    elif pending > 1:
        parts.append(f"{pending} leads not sent yet are still queued.")
    in_flight = len(_progress.get("in_flight") or [])
    if in_flight:
        parts.append(f"{in_flight} still showing as sending: check History before doing anything with "
                     f"{'it' if in_flight == 1 else 'them'}.")
    return " ".join(parts)


def progress() -> dict:
    return {"running": _running, **{k: list(v) if isinstance(v, list) else v for k, v in _progress.items()}}


def cancel() -> dict:
    """Stop before the next send (a gap in progress ends now). A send already
    handed to the transport finishes and is recorded."""
    global _cancel
    if _running:
        _cancel = True
        if _sleeping and _task is not None and not _task.done():
            _task.cancel()
    return progress()


# ---------------------------------------------------------------- retry

def _retry_prepare(lead_id: int, today: date, confirm_not_sent: bool) -> None:
    lead = service._load(lead_id)
    if lead.get("status") != "failed":
        why = (" Its day 1 may have been delivered, so it is never sent again automatically."
               if lead.get("status") == "check_delivery" else "")
        raise _fail(409, f"Only a failed lead can be retried; this one is '{lead.get('status')}'.{why}",
                    "not_failed")
    if lead.get("touch1_message_id") or lead.get("touch1_history_id"):
        raise _fail(409, "This lead has a recorded day 1 send, so it is never sent again.", "may_have_been_sent")
    if (lead.get("reached_transport") or lead.get("last_error") == INTERRUPTED_ERROR) and not confirm_not_sent:
        raise _fail(409, "This send reached the mail server and it is not certain that nothing was delivered. "
                         "Check History and the outreach mailbox's Sent folder, then confirm it was not sent.",
                    "confirm_not_sent")
    manual = service._manual_audit(lead_id)
    blockers, missing, _rendered = service._check(dict(lead, status="ready"), manual, today)
    if blockers:
        if missing:
            raise _fail(409, "This lead cannot be queued: required variables are empty.", "missing_variables",
                        missing=missing, blockers=blockers)
        raise _fail(409, "This lead cannot be queued again yet.", "queue_blocked", blockers=blockers)
    if not store.update_lead(lead_id, only_if_status=("failed",), only_if_updated_at=lead.get("updated_at"),
                             status=leads.base_status(lead), reached_transport=False, **service._RENDERED_CLEARED):
        raise _fail(409, "The lead changed meanwhile; reload it.", "lead_changed")
    service.remove_stale_pdf(lead_id, lead.get("pdf_path"))
    print(f"[Outreach] lead {lead_id} retry requested by the owner"
          + (" (confirmed not sent)" if confirm_not_sent else "") + "; queueing it again")


async def retry_failed(lead_id: int, today: date, *, confirm_not_sent: bool = False) -> dict:
    """Owner triggered, never automatic: a failed lead with no send on record
    is checked again (every queue gate) and queued again (fresh copy and PDF).
    One that reached the transport without a known non delivery needs
    confirm_not_sent. It is sent only by a later batch, which checks
    everything once more."""
    await asyncio.to_thread(_retry_prepare, lead_id, today, confirm_not_sent)
    return await service.queue(lead_id, today)


# ---------------------------------------------------------------- owner resolves a check_delivery lead

# The words the owner types to confirm a send did not leave (compared
# trimmed and case insensitive). A tick box is too easy to click by mistake
# for a decision that allows a second send to the same person.
CONFIRM_NOT_SENT_TEXT = "not sent"
RESOLVE_OUTCOMES = ("sent", "not_sent")
OWNER_NOT_SENT_ERROR = ("The owner checked History and the outreach mailbox's Sent folder and confirmed this "
                        "email was not sent.")


OWNER_NOT_SENT_DAY4_REASON = ("The owner checked History and the outreach mailbox's Sent folder and confirmed the "
                              "day 4 follow-up was not sent. The sequence ends here: it is never sent later.")
# A History row in one of these states proves nothing about acceptance; any
# other status (empty = accepted, confirmed_sent) means the server took it.
_UNPROVEN = ("unknown", "confirmed_not_sent")


def _history_time(row: dict | None) -> str | None:
    value = str((row or {}).get("timestamp") or "")[:19]
    try:
        datetime.strptime(value, _SQL_TIME)
    except ValueError:
        return None
    return value


def _day1_row(lead: dict) -> dict | None:
    """The History row of this lead's day 1: the recorded one, else the one
    carrying the recorded Message-ID, else the newest outreach day 1 row to
    the address (so a resolution never writes a second row for one send)."""
    if lead.get("touch1_history_id"):
        row = db.get_email_history_by_id(int(lead["touch1_history_id"]))
        if row:
            return row
    if lead.get("touch1_message_id"):
        row = db.get_email_history_by_message_id(lead["touch1_message_id"])
        if row:
            return row
    return db.latest_history_row(lead.get("email") or "", "outreach-d1-")


def _day4_row(lead: dict) -> dict | None:
    if lead.get("touch2_history_id"):
        return db.get_email_history_by_id(int(lead["touch2_history_id"]))
    return None


def _known_sent(lead: dict, day4: bool) -> str | None:
    """The Message-ID (or "not recorded") when the touch in doubt is known to
    have been accepted by the mail server, else None. Known: an acceptance
    time on the lead (touch1_sent_at / touch2_sent_at, written only after the
    server took it) or its History row with a status other than "unknown".
    A Message-ID alone proves nothing: it is set before the hand over (a
    delivery unknown send has one)."""
    row = _day4_row(lead) if day4 else _day1_row(lead)
    accepted_at = lead.get("touch2_sent_at") if day4 else lead.get("touch1_sent_at")
    row_accepted = row is not None and (row.get("delivery_status") or "") not in _UNPROVEN
    if not (accepted_at or row_accepted):
        return None
    mid = (row or {}).get("message_id") or ("" if day4 else lead.get("touch1_message_id")) or ""
    return mid or "not recorded"


def _claim(lead: dict, **fields) -> None:
    """Compare and set check_delivery -> the resolution, on the row as read.
    Done before any History write, so two concurrent requests write at most
    one row."""
    if not store.update_lead(lead["id"], only_if_status=("check_delivery",),
                             only_if_updated_at=lead.get("updated_at"), **fields):
        raise _fail(409, "The lead changed meanwhile; reload it.", "lead_changed")


def _resolve_day1_sent(lead: dict) -> None:
    from emailer import outreach_config
    row = _day1_row(lead)
    sent_at = (lead.get("touch1_sent_at") or _history_time(row) or _sql(_now()))[:19]
    sent_dt = datetime.strptime(sent_at, _SQL_TIME).replace(tzinfo=timezone.utc)
    message_id = lead.get("touch1_message_id") or (row or {}).get("message_id") or None
    # The follow-up schedule counts from the real send: when its window has
    # passed, the follow-up run makes the lead inactive instead of sending.
    _claim(lead, status="sent_1", touch1_history_id=(row or {}).get("id"), touch1_message_id=message_id,
           touch1_sent_at=sent_at, touch2_due_at=touch2_due_at(sent_dt), reached_transport=False, last_error=None)
    if row is not None:
        db.set_history_delivery_status(row["id"], db.DELIVERY_CONFIRMED_SENT)
        return
    # Sent but never logged (History write failed): log it now so the caps,
    # reply matching and "never twice" see it, then point the lead at it.
    history_id = db.log_email(
        lead.get("company") or "", lead.get("website") or "", (lead.get("email") or "").strip().lower(),
        outreach_config.identity().get("from_email") or "", lead.get("subject_1") or "", lead.get("body_1") or "",
        message_id=message_id or "", variant=lead.get("variant_1") or "", sector=lead.get("industry") or "",
        delivery_status=db.DELIVERY_CONFIRMED_SENT)
    store.update_lead(lead["id"], only_if_status=("sent_1",), touch1_history_id=history_id)


def _resolve_day4_sent(lead: dict) -> None:
    from outreach import sequence
    row = _day4_row(lead)
    _claim(lead, status="inactive", touch2_history_id=(row or {}).get("id") or lead.get("touch2_history_id"),
           touch2_sent_at=lead.get("touch2_sent_at") or _history_time(row) or _sql(_now()),
           inactive_reason=sequence.INACTIVE_DONE, reached_transport=False, last_error=None)
    if row is not None:
        db.set_history_delivery_status(row["id"], db.DELIVERY_CONFIRMED_SENT)


def resolve_delivery(lead_id: int, outcome: str, *, confirm_text: str | None = None) -> dict:
    """The owner's verdict on a check_delivery lead, after looking at History
    and the outreach mailbox's Sent folder. Never sends anything.

    Which touch is in doubt: a lead with touch2_due_at had its day 1 recorded,
    so the doubt is about the day 4 follow-up; otherwise about day 1.
    - "sent", day 1: sent_1 with the touch1 fields from the History row (one
      is written only when none exists) and touch2_due_at from the real send.
    - "sent", day 4: inactive (the sequence is over).
    - "not_sent": refused (409 known_sent) when the mail server is known to
      have accepted that touch (_known_sent); otherwise only with
      confirm_text "not sent". Day 1: failed with reached_transport and the
      touch1 fields cleared and the History row confirmed_not_sent, so
      retry_failed can queue it again. Day 4: inactive (day 1 is on record,
      so the lead is never emailed again).
    The lead moves first (compare and set on check_delivery and updated_at);
    History is written only after that."""
    if outcome not in RESOLVE_OUTCOMES:
        raise _fail(422, "outcome must be 'sent' or 'not_sent'.", "invalid_outcome")
    lead = service._load(lead_id)
    if lead.get("status") != "check_delivery":
        raise _fail(409, f"Only a lead in Check delivery can be resolved; this one is '{lead.get('status')}'.",
                    "not_check_delivery")
    day4 = bool(lead.get("touch2_due_at"))
    if outcome == "sent":
        (_resolve_day4_sent if day4 else _resolve_day1_sent)(lead)
    else:
        known = _known_sent(lead, day4)
        if known:
            raise _fail(409, f"The mail server accepted this email (Message-ID {known}). It cannot be marked as "
                             "not sent.", "known_sent", message_id=known)
        if str(confirm_text or "").strip().lower() != CONFIRM_NOT_SENT_TEXT:
            raise _fail(409, "Type NOT SENT to confirm that History and the outreach mailbox's Sent folder show "
                             "this email was not sent.", "confirmation_required")
        row = _day4_row(lead) if day4 else _day1_row(lead)
        if day4:
            _claim(lead, status="inactive", reached_transport=False, inactive_reason=OWNER_NOT_SENT_DAY4_REASON,
                   last_error=None)
        else:
            _claim(lead, status="failed", reached_transport=False, touch1_history_id=None, touch1_message_id=None,
                   touch1_sent_at=None, last_error=OWNER_NOT_SENT_ERROR)
        if row is not None:
            db.set_history_delivery_status(int(row["id"]), db.DELIVERY_CONFIRMED_NOT_SENT)
    print(f"[Outreach] lead {lead_id} check_delivery resolved by the owner: {outcome} "
          f"({'day 4' if day4 else 'day 1'})")
    return store.get_lead(lead_id)
