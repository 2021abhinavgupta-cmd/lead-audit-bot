"""
Day 1 batch sender (Task 8): the only place a cold first touch goes out.

One batch at a time, one geography per batch (owner brief: never mix
geographies), at most the weekly and daily remaining, paced with a random
OUTREACH_SEND_GAP_MIN_S to OUTREACH_SEND_GAP_MAX_S gap between two sends
(none after the last). The importer/audit_runner.py pattern: one module level
asyncio.Task, progress in a module dict, cancel stops before the next send.

Right before EVERY send, _send_one runs every gate again on the lead as it is
now (not as it was when the batch started): still queued and not archived, no
genuine reply on record (-> replied_manual), not suppressed (-> unsubscribed),
every queue blocker of outreach.service (audit age, already emailed, duplicate
active lead, score, industry, geography, mailbox), the copy rules on the exact
stored subject and body that will go out, the variant and the stored PDF.
Then the send guard (pause, outreach sender, caps). Only then is the lead
claimed (compare and set queued -> sending_1), and only a claimed lead reaches
the transport, so it can never be sent twice.

Outcomes of one send:
- sent: email_history row (variant, real Message-ID, the real sender
  address), lead sent_1 with touch1_* and touch2_due_at (10:00 IST on day 4).
- guard refusal (paused 423, caps 429, sender 409): lead back to queued, the
  batch stops, the rest stay queued.
- transport error: lead failed with the error. Retrying is the owner's call
  (retry_failed re-runs every check and queues it again; never automatic).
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
from emailer.smtp_sender import DeliveryUnknownError
from outreach import leads, service, store
from outreach import copy as outreach_copy
from storage import db

IST = ZoneInfo("Asia/Kolkata")
_SQL_TIME = "%Y-%m-%d %H:%M:%S"
_ERROR_MAX = 500

INTERRUPTED_ERROR = "Interrupted while sending. Check History before retrying."
INTERRUPTED_SENT_ERROR = (
    "Interrupted while sending, and History already has a send to this address, so the day 1 "
    "email may have been delivered. Check the outreach mailbox's Sent folder. It is never sent "
    "again automatically."
)
# Plain transport failures in a row before the batch stops (a bad password
# would otherwise fail every lead of the batch one by one).
MAX_CONSECUTIVE_FAILURES = 2
# Stops that leave the lead they happened on still queued.
_DELIVERY_STOPS = ("delivery_unknown", "history_failed", "error")

_task: asyncio.Task | None = None
_running = False
_cancel = False
_sleeping = False


def _blank_progress() -> dict:
    return {"batch_id": None, "geography": None, "total": 0, "sent": 0, "failed": 0, "skipped": 0,
            "pending": 0, "current": None, "next_send_at": None, "stopped": None, "message": None,
            "check_delivery": [], "results": []}


_progress = _blank_progress()


def _reset_for_tests() -> None:
    global _task, _running, _cancel, _sleeping
    _task, _running, _cancel, _sleeping = None, False, False, False
    _progress.clear()
    _progress.update(_blank_progress())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _today() -> date:
    """The sending day in India (audit age and copy dates are IST dates)."""
    return _now().astimezone(IST).date()


def _sql(when: datetime) -> str:
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    return when.strftime(_SQL_TIME)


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
    low = max(0, int(getattr(config, "OUTREACH_SEND_GAP_MIN_S", 60) or 0))
    high = max(0, int(getattr(config, "OUTREACH_SEND_GAP_MAX_S", 240) or 0))
    return (high, low) if high < low else (low, high)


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


def _send_one(lead_id: int, batch_id: int, sender) -> str:
    """Re-check, claim, send and record one lead. Returns "sent",
    "skipped:<reason>", "failed:<error>" or "stopped:<code>" (the batch must
    stop). Blocking: the runner calls it through asyncio.to_thread."""
    lead = store.get_lead(lead_id)
    if lead is None:
        return "skipped:not_found"
    if lead.get("status") != "queued":
        return "skipped:not_queued"
    if lead.get("archived_at"):
        return "skipped:archived"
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

    # Claim: only the row exactly as checked above, still queued and active.
    if not store.update_lead(lead_id, only_if_status=("queued",), only_if_updated_at=lead.get("updated_at"),
                             only_if_active=True, status="sending_1", batch_id=batch_id):
        return "skipped:changed"

    subject, body = lead["subject_1"], lead["body_1"]
    try:
        message_id = sender.send_email(email, subject, body, send_kind="first_touch")
    except send_guard.SendRefused as e:
        # Raised before the transport (or before a retry of a transient
        # failure that delivered nothing): put the lead back.
        store.update_lead(lead_id, only_if_status=("sending_1",), status="queued")
        print(f"[Outreach] batch {batch_id} stopped at lead {lead_id}: {e.message}")
        return f"stopped:{e.code}"
    except DeliveryUnknownError as e:
        return _delivery_unknown(lead, sender, subject, body, e)
    except Exception as e:
        error = _err(str(e) or type(e).__name__)
        store.update_lead(lead_id, only_if_status=("sending_1",), status="failed", last_error=error)
        print(f"[Outreach] day 1 to lead {lead_id} failed: {error}")
        return f"failed:{error}"
    if not message_id:
        # BaseSender's last moment suppression check: nothing was sent.
        store.update_lead(lead_id, only_if_status=("sending_1",), status="unsubscribed",
                          last_error="On the suppression list, so day 1 was not sent.")
        return "skipped:suppressed"
    return _record_sent(lead, batch_id, sender, subject, body, message_id)


def _delivery_unknown(lead: dict, sender, subject: str, body: str, e: Exception) -> str:
    """Logged as a send (flagged), the lead parked for a manual check, the
    batch stopped. Never retried: a retry could deliver it twice."""
    lead_id = lead["id"]
    message_id = getattr(e, "message_id", "") or ""
    history_id = None
    try:
        history_id = _log(lead, sender, subject, body, message_id, delivery_status="unknown")
    except Exception as log_error:
        print(f"[Outreach] WARNING: could not log the delivery unknown send to lead {lead_id}: {log_error}")
    store.update_lead(lead_id, only_if_status=("sending_1",), status="check_delivery",
                      touch1_message_id=message_id or None, touch1_history_id=history_id,
                      last_error=_err(str(e)))
    print(f"[Outreach] DELIVERY UNKNOWN for lead {lead_id} ({lead.get('email')}), from {sender.from_email}: "
          f"{e}. Check the outreach mailbox's Sent folder; it will not be sent again.")
    return "stopped:delivery_unknown"


def _record_sent(lead: dict, batch_id: int, sender, subject: str, body: str, message_id: str) -> str:
    lead_id = lead["id"]
    sent_at = _now()
    history_id, log_error = None, None
    for _attempt in range(2):
        try:
            history_id = _log(lead, sender, subject, body, message_id)
            break
        except Exception as e:
            log_error = e
    if history_id is None:
        # It was sent, but neither the caps nor the "never twice" check can
        # see it: park it for the owner and stop the batch.
        store.update_lead(lead_id, only_if_status=("sending_1",), status="check_delivery",
                          touch1_message_id=message_id, touch1_sent_at=_sql(sent_at),
                          last_error=_err(f"Sent (Message-ID {message_id}) but the History row could not be "
                                          f"written ({log_error}). Do not resend; add it to History by hand."))
        print(f"[Outreach] WARNING: lead {lead_id} was sent but History could not be written: {log_error}")
        return "stopped:history_failed"
    updated = store.update_lead(
        lead_id, only_if_status=("sending_1",), status="sent_1", touch1_sent_at=_sql(sent_at),
        touch1_message_id=message_id, touch1_history_id=history_id, touch2_due_at=touch2_due_at(sent_at),
        batch_id=batch_id, last_error=None)
    if not updated:
        print(f"[Outreach] WARNING: lead {lead_id} was sent (History {history_id}) but is no longer sending_1")
    print(f"[Outreach] day 1 sent to {lead.get('email')} from {sender.from_email} "
          f"({lead.get('variant_1')}, lead {lead_id}, batch {batch_id})")
    return "sent"


# ---------------------------------------------------------------- interrupted sends

def _settle_interrupted(lead: dict) -> bool:
    """A lead left in sending_1 (crash or an unexpected error mid send). If
    anything says the send may have happened (a History row to the address,
    a recorded Message-ID) it goes to check_delivery and is never resent;
    otherwise failed with INTERRUPTED_ERROR (a retry then needs the owner to
    confirm the Sent folder has nothing)."""
    email = (lead.get("email") or "").strip().lower()
    maybe_sent = bool(lead.get("touch1_message_id") or lead.get("touch1_history_id")
                      or (email and db.has_been_emailed(email)))
    if maybe_sent:
        return store.update_lead(lead["id"], only_if_status=("sending_1",), status="check_delivery",
                                 last_error=INTERRUPTED_SENT_ERROR)
    return store.update_lead(lead["id"], only_if_status=("sending_1",), status="failed",
                             last_error=INTERRUPTED_ERROR)


def reset_interrupted() -> int:
    """At app start: leads a crashed process left in sending_1 are settled
    (_settle_interrupted) and batches left running are marked interrupted.
    Returns the number of leads changed. Never re-queues anything."""
    if _running:
        return 0
    changed = 0
    for lead in store.list_leads(status="sending_1", include_archived=True):
        if _settle_interrupted(lead):
            changed += 1
            print(f"[Outreach] lead {lead['id']} was interrupted while sending; check History before retrying")
    conn = store._connect()
    try:
        conn.execute("UPDATE outreach_batches SET status = 'interrupted', error = ? WHERE status = 'running'",
                     ("The app stopped while this batch was sending.",))
        conn.commit()
    finally:
        conn.close()
    return changed


# ---------------------------------------------------------------- batches

def _create_batch(geography: str, ids: list[int]) -> int:
    conn = store._connect()
    try:
        cur = conn.execute("INSERT INTO outreach_batches (geography, lead_ids_json, status) VALUES (?, ?, 'running')",
                           (geography, json.dumps(ids)))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _finish_batch(batch_id: int, status: str, error: str | None) -> None:
    conn = store._connect()
    try:
        conn.execute("UPDATE outreach_batches SET status = ?, sent_count = ?, failed_count = ?, error = ? "
                     "WHERE id = ?", (status, _progress["sent"], _progress["failed"], error, batch_id))
        conn.commit()
    finally:
        conn.close()


def _validate(lead_ids, sender) -> tuple[list[int], str]:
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
    first_email = (rows[0][1].get("email") or "").strip().lower()
    try:
        send_guard.check(sender.from_email, first_email, kind="first_touch",
                         reply_to=getattr(sender, "reply_to", None))
    except send_guard.SendRefused as e:
        raise service.FlowError(e.http_status, e.to_detail())
    return ids, geographies[0]


async def start_batch(lead_ids: list[int], *, sender=None, sleep=asyncio.sleep, rng=random.uniform) -> dict:
    """Check the batch (all queued and active, one geography, within the
    weekly and daily remaining, the guard allows sending) and start the one
    background run. Raises FlowError: 409 batch_running / not_queued /
    mixed_geography, 429 weekly_cap / daily_cap, the guard's 423 / 409.
    Call from the event loop."""
    global _task, _running, _cancel
    if _running:
        raise _fail(409, "A batch is already sending. Wait for it to finish or cancel it.", "batch_running")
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
    _cancel = False
    _progress.clear()
    _progress.update(_blank_progress(), batch_id=batch_id, geography=geography, total=len(ids), pending=len(ids))
    print(f"[Outreach] batch {batch_id} started: {len(ids)} {geography} leads from {sender.from_email}")
    _task = asyncio.get_running_loop().create_task(_run(batch_id, ids, sender, sleep, rng))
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


async def _run(batch_id: int, ids: list[int], sender, sleep, rng) -> None:
    global _running
    status, error = "done", None
    consecutive_failures = 0
    gap_due = False
    try:
        for lead_id in ids:
            if _cancel:
                status = "cancelled"
                break
            if gap_due and not await _gap(sleep, rng):
                status = "cancelled"
                break
            lead = await asyncio.to_thread(store.get_lead, lead_id) or {}
            _progress["current"] = lead.get("company") or lead.get("email")
            if _cancel:  # pressed while the lead was being read
                status = "cancelled"
                break
            try:
                outcome = await asyncio.to_thread(_send_one, lead_id, batch_id, sender)
            except Exception as e:
                print(f"[Outreach] batch {batch_id}: lead {lead_id} crashed the sender: {type(e).__name__}: {e}")
                fresh = await asyncio.to_thread(store.get_lead, lead_id)
                if fresh and fresh.get("status") == "sending_1":
                    await asyncio.to_thread(_settle_interrupted, fresh)
                outcome = "stopped:error"
            kind, _, detail = outcome.partition(":")
            _progress["results"].append({"lead_id": lead_id, "outcome": outcome})
            if kind != "stopped" or detail in _DELIVERY_STOPS:
                _progress["pending"] -= 1
            if kind == "sent":
                _progress["sent"] += 1
                consecutive_failures, gap_due = 0, True
            elif kind == "failed":
                _progress["failed"] += 1
                consecutive_failures, gap_due = consecutive_failures + 1, True
            elif kind == "skipped":
                _progress["skipped"] += 1
            if kind == "stopped":
                status, error = "stopped", detail
                if detail in _DELIVERY_STOPS:
                    _progress["check_delivery"].append(lead_id)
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
        _progress["current"] = None
        _progress["next_send_at"] = None
        _progress["stopped"] = "cancelled" if status == "cancelled" else error
        _progress["message"] = _STOP_MESSAGES.get(_progress["stopped"]) if _progress["stopped"] else None
        try:
            _finish_batch(batch_id, status, error)
        except Exception as e:
            print(f"[Outreach] could not record the end of batch {batch_id}: {e}")
        print(f"[Outreach] batch {batch_id} {status}: {_progress['sent']} sent, {_progress['failed']} failed, "
              f"{_progress['skipped']} skipped" + (f" ({error})" if error else ""))
        _running = False


_STOP_MESSAGES = {
    "cancelled": "Cancelled. The leads not sent yet are still queued.",
    "sending_paused": "Sending was paused. The leads not sent yet are still queued.",
    "weekly_cap": "The weekly cap was reached. The leads not sent yet are still queued.",
    "daily_cap": "The daily limit was reached. The leads not sent yet are still queued.",
    "delivery_unknown": "Delivery unknown for one lead (see Check delivery): check the outreach mailbox's Sent "
                        "folder. The batch stopped; the leads not sent yet are still queued.",
    "history_failed": "A lead was sent but History could not be written. The batch stopped.",
    "repeated_failures": "Sends kept failing, so the batch stopped. Check the error on the failed leads.",
}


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
    if lead.get("last_error") == INTERRUPTED_ERROR and not confirm_not_sent:
        raise _fail(409, "This send was interrupted. Check History and the outreach mailbox's Sent folder, "
                         "then confirm it was not sent.", "confirm_not_sent")
    manual = service._manual_audit(lead_id)
    blockers, missing, _rendered = service._check(dict(lead, status="ready"), manual, today)
    if blockers:
        if missing:
            raise _fail(409, "This lead cannot be queued: required variables are empty.", "missing_variables",
                        missing=missing, blockers=blockers)
        raise _fail(409, "This lead cannot be queued again yet.", "queue_blocked", blockers=blockers)
    if not store.update_lead(lead_id, only_if_status=("failed",), only_if_updated_at=lead.get("updated_at"),
                             status=leads.base_status(lead), **service._RENDERED_CLEARED):
        raise _fail(409, "The lead changed meanwhile; reload it.", "lead_changed")
    service.remove_stale_pdf(lead_id, lead.get("pdf_path"))
    print(f"[Outreach] lead {lead_id} retry requested by the owner; queueing it again")


async def retry_failed(lead_id: int, today: date, *, confirm_not_sent: bool = False) -> dict:
    """Owner triggered, never automatic: a failed lead with no send on record
    is checked again (every queue gate) and queued again (fresh copy and PDF).
    It is sent only by a later batch, which checks everything once more."""
    await asyncio.to_thread(_retry_prepare, lead_id, today, confirm_not_sent)
    return await service.queue(lead_id, today)
