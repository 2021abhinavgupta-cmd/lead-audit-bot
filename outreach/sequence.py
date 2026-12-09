"""
The day 4-5 follow-up (Task 9): touch 2 of the 2 touch sequence, then the
lead is Inactive. Never a third email (owner brief, D2).

Touch 2 replies to the day 1 email (In-Reply-To / References = the day 1
Message-ID, subject "Re: <day 1 subject>") with the numbered breakdown from
the manual audit, so the body stands on its own; the audit PDF built at queue
time is attached when config.OUTREACH_FOLLOWUP_ATTACH_PDF is on (and the PDF
line is dropped from the body when it is off).

When: due at 10:00 IST on day 4 (lead.touch2_due_at, day 1 = the IST date of
the day 1 send), weekdays 09:00 to 19:00 IST only, through the end of day 5
(config.OUTREACH_FOLLOWUP_LAST_DAY, owner decision 2026-11-18). Not sent by
then (pause, caps, a weekend): the lead goes Inactive without it, never
later. A day 4 on a Saturday with day 5 on a Sunday therefore gets no
follow-up; a day 4 on a Sunday goes on Monday (day 5).

The copy is the day 4 subject and body rendered and copy checked at queue
time (outreach_leads.subject_2 / body_2, schema v24), next to the PDF built
then. It is never re-rendered from an audit that may since have aged; it is
checked again against the copy rules (copy_problems, 100 words, numbered
points, recorded numbers only) right before sending, and the PDF must still
match its sha256. Only a lead queued before v24 (no stored copy) is rendered
now, and only while its audit is not too old.

Replies stop every touch: right before EACH send the reply mailboxes are
scanned (check_replies) and the send goes only if that scan of the outreach
mailbox succeeded and is fresh (reply_checker.outreach_replies_fresh); a lead
whose day 1 went from the legacy mailbox also needs the legacy scan. Then
the lead is checked as it is now: not archived, no genuine reply
(-> replied_manual), no bounce (-> bounced), not suppressed
(-> unsubscribed), no other History row to the address than its own day 1
(-> inactive), still inside its window. Then the send guard (pause, outreach
sender, weekly / daily cap): a refusal stops the run and the rest are
deferred (they stay sent_1 for the next run). Only then is the lead claimed
(compare and set sent_1 -> sending_2 on the row as checked, not archived),
and only a claimed lead reaches the transport.

Outcomes: sent (History row variant outreach-d4, followup_of = the day 1
row; lead inactive with touch2_*); transport failure -> failed (never
retried: a lead with a day 1 on record cannot be retried); delivery unknown
-> a flagged History row, check_delivery, the run stops.

One sender at a time across processes: a run holds a lease row in
outreach_batches (geography "followup", the day 1 runner's lease: a live day
1 batch blocks a follow-up run and the other way round), refreshed during
gaps and after each send; a heartbeat that updates nothing means another
process took the lease, and the run stops before the next send.
"""
import json
import random
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from emailer import reply_checker, send_guard
from emailer.smtp_sender import DeliveryUnknownError, NotDeliveredError
from outreach import runner, service, store
from outreach import copy as outreach_copy
from storage import db

IST = ZoneInfo("Asia/Kolkata")
_SQL_TIME = "%Y-%m-%d %H:%M:%S"
# The outreach scan the follow-up relies on must be this recent (the run
# scans right before each send, so a scan older than this did not happen).
REPLY_FRESH_HOURS = 0.5
LEASE_GEOGRAPHY = "followup"
LAST_RUN_KEY = "outreach_followups_last_run"
MAX_CONSECUTIVE_FAILURES = 2
# Follow-ups go out only between these IST hours on a weekday (end
# exclusive), checked before every send, not once per run.
SEND_HOURS_IST = (9, 19)

INACTIVE_DONE = "Day 1 and the day 4 follow-up were sent with no reply: the sequence is over."
def last_day_number() -> int:
    """The last day (day 1 = the IST date of the day 1 send) the follow-up
    may go out: config.OUTREACH_FOLLOWUP_LAST_DAY, default 5, never below 4."""
    try:
        return max(4, int(getattr(config, "OUTREACH_FOLLOWUP_LAST_DAY", 5) or 5))
    except (TypeError, ValueError):
        return 5


def _inactive_window() -> str:
    return (f"The follow-up could not go out by day {last_day_number()} (weekend, pause or caps), so it was "
            "not sent. It is never sent later.")
INACTIVE_EMAILED = ("History has another email to this address besides this lead's day 1, so the follow-up "
                    "was not sent (never more than two emails).")

# Set while the app's POST /api/outreach/followups/run task is running.
_route_running = False


def _reset_for_tests() -> None:
    global _route_running
    _route_running = False


def _utc(when: datetime | None) -> datetime:
    when = when or datetime.now(timezone.utc)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _sql(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(_SQL_TIME)


def _err(text) -> str:
    return str(text or "")[:500]


def _blank() -> dict:
    return {"skipped": None, "stop": None, "reason": None, "sent": [], "stopped": [], "inactive": [],
            "failed": [], "deferred": [], "check_delivery": [], "started_at": None, "finished_at": None}


# ---------------------------------------------------------------- the window

def _parse(value) -> datetime | None:
    try:
        return datetime.strptime(str(value or "")[:19], _SQL_TIME).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def day1_date(lead: dict) -> date | None:
    """The IST date of the day 1 send (from touch1_sent_at, else 3 days
    before touch2_due_at)."""
    sent = _parse(lead.get("touch1_sent_at"))
    if sent is not None:
        return sent.astimezone(IST).date()
    due = _parse(lead.get("touch2_due_at"))
    return due.astimezone(IST).date() - timedelta(days=3) if due else None


def last_day(lead: dict) -> date | None:
    """The last IST date the follow-up may go out (day OUTREACH_FOLLOWUP_LAST_DAY)."""
    first = day1_date(lead)
    return first + timedelta(days=last_day_number() - 1) if first else None


def in_sending_hours(when: datetime) -> bool:
    """A weekday between 09:00 and 19:00 IST."""
    local = when.astimezone(IST)
    return local.weekday() < 5 and SEND_HOURS_IST[0] <= local.hour < SEND_HOURS_IST[1]


def _monotonic() -> float:
    """time.monotonic, behind a module name tests can replace."""
    return time.monotonic()


class _Clock:
    """The run's notion of now: the start time plus the real (monotonic) time
    elapsed, so the hours and the last day window are checked as of each
    send. A real time.sleep is already inside the monotonic elapsed time and
    is not added again; only an injected test sleep (which does not pass
    real time) is added on top, so tests can move the clock."""

    def __init__(self, start: datetime, sleep):
        self.start = start
        self.t0 = _monotonic()
        self.slept = 0.0
        self._sleep = sleep
        self._fake_sleep = sleep is not time.sleep

    def now(self) -> datetime:
        extra = self.slept if self._fake_sleep else 0.0
        return self.start + timedelta(seconds=(_monotonic() - self.t0) + extra)

    def sleep(self, seconds: float) -> None:
        self._sleep(seconds)
        self.slept += seconds


def _past_window(lead: dict, now: datetime) -> bool:
    last = last_day(lead)
    return last is not None and now.astimezone(IST).date() > last


# ---------------------------------------------------------------- run times

# When the follow-up run is started automatically, by scheduler.py and by
# the web app's own job (app._followup_job, OUTREACH_FOLLOWUPS_IN_APP): twice
# a weekday; a run skipped because another process held the lease ("busy")
# is retried every FOLLOWUP_RETRY_MINUTES until 18:00 IST. Both may run at
# once: the shared lease means only one of them ever sends.
FOLLOWUP_RUN_TIMES_IST = ((10, 30), (15, 30))
FOLLOWUP_RETRY_MINUTES = 15
FOLLOWUP_RETRY_UNTIL_IST = (18, 0)


def next_followup_run(now: datetime) -> datetime:
    """The first weekday FOLLOWUP_RUN_TIMES_IST moment strictly after `now`
    (aware), in IST."""
    local = _utc(now).astimezone(IST)
    day = local.date()
    for _ in range(8):
        if day.weekday() < 5:
            for hour, minute in FOLLOWUP_RUN_TIMES_IST:
                at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)
                if at > local:
                    return at
        day += timedelta(days=1)
    raise RuntimeError("no follow-up run time found")   # unreachable: a week has weekdays


def busy_retry_at(now: datetime) -> datetime | None:
    """When to retry a run skipped as busy at `now`: FOLLOWUP_RETRY_MINUTES
    later, or None when that is past 18:00 IST or on another day."""
    current = _utc(now).astimezone(IST)
    retry = current + timedelta(minutes=FOLLOWUP_RETRY_MINUTES)
    until = retry.replace(hour=FOLLOWUP_RETRY_UNTIL_IST[0], minute=FOLLOWUP_RETRY_UNTIL_IST[1],
                          second=0, microsecond=0)
    if retry.date() != current.date() or retry > until:
        return None
    return retry


# ---------------------------------------------------------------- capacity

def _utcnow() -> datetime:
    """datetime.now(UTC), behind a module name tests can replace."""
    return datetime.now(timezone.utc)


def _overlaps_sending_hours(start: datetime, end: datetime) -> bool:
    """True when [start, end) contains a weekday 09:00 to 19:00 IST moment."""
    if start >= end:
        return False
    day = start.astimezone(IST).date()
    last = end.astimezone(IST).date()
    while day <= last:
        if day.weekday() < 5:
            opens = datetime(day.year, day.month, day.day, SEND_HOURS_IST[0], tzinfo=IST)
            closes = datetime(day.year, day.month, day.day, SEND_HOURS_IST[1], tzinfo=IST)
            if max(start, opens) < min(end, closes):
                return True
        day += timedelta(days=1)
    return False


def followup_reserve_ids(now: datetime | None = None) -> list[int]:
    """Leads whose day 4 follow-up can still go out in the rest of this cap
    week (Monday 00:00 IST weeks, send_guard.week_start_utc): not archived,
    sent_1 (or sending_2, mid send and not counted yet), touch 2 not sent,
    and their window (touch2_due_at, 10:00 IST day 4, to the end of day
    OUTREACH_FOLLOWUP_LAST_DAY) overlaps weekday sending hours between now
    and the end of the week."""
    now = _utc(now or _utcnow())
    week_end = (send_guard.week_start_utc(now).replace(tzinfo=timezone.utc) + timedelta(days=7))
    ids = []
    for lead in store.list_leads(status="sent_1") + store.list_leads(status="sending_2"):
        if lead.get("touch2_sent_at") or lead.get("archived_at"):
            continue
        due = _parse(lead.get("touch2_due_at"))
        last = last_day(lead)
        if due is None or last is None:
            continue
        window_end = datetime(last.year, last.month, last.day, tzinfo=IST) + timedelta(days=1)
        if _overlaps_sending_hours(max(now, due), min(window_end, week_end)):
            ids.append(lead["id"])
    return ids


def followup_reserve(now: datetime | None = None) -> int:
    """How many sends this cap week must stay free for due follow-ups."""
    return len(followup_reserve_ids(now))


def day1_capacity(now: datetime | None = None) -> dict:
    """What a day 1 batch may use now: day1_remaining = min(weekly remaining,
    daily remaining) minus followup_reserve, never below 0. The daily
    (rolling 24 h) limit is handled the simplest sound way: the whole
    reserve is also held back from it, so a day 1 batch can never take a
    send a follow-up due this week needs, whichever cap binds first (it may
    hold back more than strictly needed on a day no follow-up is due).
    Follow-ups themselves are limited only by the caps, never by this."""
    weekly = send_guard.weekly_usage()
    daily = send_guard.daily_usage()
    reserve = followup_reserve(now)
    room = min(weekly["remaining"], daily["remaining"])
    return {"weekly_remaining": weekly["remaining"], "daily_remaining": daily["remaining"],
            "followup_reserve": reserve, "day1_remaining": max(0, room - reserve)}


# ---------------------------------------------------------------- lease

def _acquire_lease() -> int | None:
    """A lease row for this run, or None while another lease (a day 1 batch
    or a follow-up run, in any process) is live."""
    conn = store._connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if runner._live_batch_ids(conn):
            conn.rollback()
            return None
        cur = conn.execute("INSERT INTO outreach_batches (geography, lead_ids_json, status, heartbeat_at) "
                           "VALUES (?, '[]', 'running', ?)", (LEASE_GEOGRAPHY, runner._stamp()))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _release(batch_id: int, result: dict) -> None:
    conn = store._connect()
    try:
        status = "stopped" if result.get("stop") else "done"
        conn.execute("UPDATE outreach_batches SET status = ?, sent_count = ?, failed_count = ?, error = ?, "
                     "lead_ids_json = ? WHERE id = ? AND status = 'running'",
                     (status, len(result["sent"]), len(result["failed"]), result.get("stop"),
                      json.dumps(result["sent"]), batch_id))
        conn.commit()
    finally:
        conn.close()


def _gap(sleep, rng, batch_id: int) -> bool:
    """One random gap between two sends, in slices so the lease stays fresh.
    False when the lease was lost meanwhile."""
    low, high = runner._gap_bounds()
    remaining = min(max(float(rng(low, high)), low), high)
    step = runner._heartbeat_every()
    while remaining > 0:
        chunk = min(step, remaining)
        sleep(chunk)
        remaining -= chunk
        if runner._heartbeat(batch_id) == 0:
            return False
    return True


# ---------------------------------------------------------------- reply scan

def _scan(check) -> tuple[dict | None, str | None]:
    """(summary, None) when the reply data may be relied on now, else
    (None, why). Never raises."""
    try:
        summary = check() or {}
    except Exception as e:
        return None, _err(f"reply check failed: {e}")
    boxes = summary.get("mailboxes") or {}
    if (config.OUTREACH_FROM_EMAIL or "").strip():
        if boxes.get("outreach") != "ok":
            return None, _err(f"the outreach mailbox was not scanned ({boxes.get('outreach') or 'not configured'})")
        try:
            fresh = reply_checker.outreach_replies_fresh(max_age_hours=REPLY_FRESH_HOURS)
        except Exception:
            fresh = False
        if not fresh:
            return None, "the outreach mailbox scan is not fresh"
    elif "ok" not in boxes.values():
        return None, "no reply mailbox was scanned"
    return summary, None


def _scan_holding_lease(check, batch_id: int) -> tuple[dict | None, str | None, bool]:
    """_scan while a side thread keeps the lease fresh (a scan of a large
    mailbox can take longer than the lease). Returns (summary, why,
    lease_lost); the lease is checked and refreshed again right after the
    scan, before anything is claimed."""
    done, lost = threading.Event(), threading.Event()

    def beat():
        while not done.wait(runner._heartbeat_every()):
            try:
                if runner._heartbeat(batch_id) == 0:
                    lost.set()
                    return
            except Exception as e:
                print(f"[Outreach] follow-up lease heartbeat failed during the reply scan: {e}")

    beater = threading.Thread(target=beat, name="followup-lease", daemon=True)
    beater.start()
    try:
        summary, why = _scan(check)
    finally:
        done.set()
        beater.join(timeout=10)
    try:
        if lost.is_set() or not runner.lease_held(batch_id) or runner._heartbeat(batch_id) == 0:
            return None, None, True
    except Exception as e:
        print(f"[Outreach] could not check the follow-up lease after the reply scan: {e}")
        return None, None, True
    return summary, why, False


def _needs_legacy(lead: dict) -> bool:
    """True when the lead's day 1 went from another address than the outreach
    sender (its replies then land in the legacy mailbox)."""
    row = db.get_email_history_by_id(lead.get("touch1_history_id")) if lead.get("touch1_history_id") else None
    sent_from = send_guard.domain_of((row or {}).get("sender_email") or "")
    outreach = send_guard.domain_of(config.OUTREACH_FROM_EMAIL or "")
    return bool(sent_from) and bool(outreach) and sent_from != outreach


# ---------------------------------------------------------------- copy

def _pdf_name(lead: dict) -> str:
    brand = re.sub(r"[^A-Za-z0-9 ]+", "", outreach_copy.brand_name(lead) or "").strip() or "Instagram"
    return f"{brand} Instagram audit.pdf"


def _day4_copy(lead: dict, today: date, attach: bool) -> tuple[str, str, list[str]]:
    """(subject, body, problems) of the follow-up as it would go out now."""
    manual = service._manual_audit(lead["id"])
    if manual is None:
        return "", "", ["the lead has no manual audit any more"]
    subject, body = lead.get("subject_2") or "", lead.get("body_2") or ""
    if not subject.strip() or not body.strip():
        # Queued before the copy was stored (schema v24): render it now, but
        # only from an audit that is still fresh.
        age = service.audit_age_problem(manual, today)
        if age:
            return "", "", [f"no stored day 4 copy and {age}"]
        try:
            subject, body = outreach_copy.render_day4(lead, manual, lead.get("subject_1") or "", attach_pdf=True)
        except ValueError as e:
            return "", "", [str(e)]
    body = outreach_copy.day4_body_for(body, attach)
    problems = []
    if not subject.lower().startswith("re:"):
        problems.append("the subject is not a reply to day 1")
    allowed = outreach_copy.allowed_numbers_for(lead, manual, today)
    problems += outreach_copy.copy_problems(subject, body, allowed=allowed, max_words=outreach_copy.MAX_WORDS,
                                            numbered_points=True)
    return subject, body, problems


# ---------------------------------------------------------------- one lead

def _log(lead: dict, sender, subject: str, body: str, message_id: str, delivery_status: str = "") -> int:
    return db.log_email(
        lead.get("company") or "", lead.get("website") or "", (lead.get("email") or "").strip().lower(),
        sender.from_email, subject, body, message_id=message_id or "", variant=outreach_copy.DAY4_VARIANT,
        followup_of=lead.get("touch1_history_id"), sector=lead.get("industry") or "",
        delivery_status=delivery_status)


def _log_with_retry(lead, sender, subject, body, message_id, delivery_status=""):
    last_error = None
    for _attempt in range(2):
        try:
            return _log(lead, sender, subject, body, message_id, delivery_status), None
        except Exception as e:
            last_error = e
    return None, last_error


def _stop(lead: dict, status: str, **fields) -> bool:
    return store.update_lead(lead["id"], only_if_status=("sent_1",), only_if_updated_at=lead.get("updated_at"),
                             status=status, **fields)


def _followup_one(lead_id: int, sender, now: datetime, summary: dict, clock=None) -> tuple[str, str, bool]:
    """Re-check, claim, send and record one follow-up. Returns (kind, detail,
    reached_transport); kind is sent / failed / stopped / inactive /
    deferred / skipped / check_delivery. With `clock`, the sending hours and
    the last day window are checked again as of right before the claim."""
    lead = store.get_lead(lead_id)
    if lead is None:
        return "skipped", "not_found", False
    if lead.get("status") != "sent_1":
        return "skipped", "not_sent_1", False
    if lead.get("archived_at"):
        return "skipped", "archived", False
    email = (lead.get("email") or "").strip().lower()
    today = now.astimezone(IST).date()

    if email and db.has_genuine_reply_from(email):
        _stop(lead, "replied_manual", replied_at=_sql(now), last_error=None)
        print(f"[Outreach] lead {lead_id} replied; no follow-up (Replied - Manual)")
        return "stopped", "replied", False
    if email and db.has_bounce_for(email):
        _stop(lead, "bounced", last_error="The day 1 email bounced, so no follow-up was sent.")
        print(f"[Outreach] lead {lead_id} bounced; no follow-up")
        return "stopped", "bounced", False
    if email and db.is_suppressed(email):
        _stop(lead, "unsubscribed", last_error="On the suppression list, so the follow-up was not sent.")
        return "stopped", "suppressed", False
    if _past_window(lead, now):
        _stop(lead, "inactive", inactive_reason=_inactive_window())
        return "inactive", "window", False
    if not email or not lead.get("touch1_message_id") or not lead.get("touch1_history_id"):
        store.update_lead(lead_id, only_if_status=("sent_1",), status="failed",
                          last_error="No day 1 Message-ID or History row on record, so the follow-up cannot be "
                                     "threaded and was not sent.")
        return "failed", "no_day1", False
    if db.has_been_emailed(email, exclude_history_ids=[lead["touch1_history_id"]]):
        _stop(lead, "inactive", inactive_reason=INACTIVE_EMAILED)
        print(f"[Outreach] lead {lead_id}: another email to {email} is in History; no follow-up")
        return "inactive", "already_emailed", False
    if _needs_legacy(lead) and (summary.get("mailboxes") or {}).get("legacy") != "ok":
        store.update_lead(lead_id, only_if_status=("sent_1",),
                          last_error="Day 1 went from the legacy mailbox, which was not scanned for replies; "
                                     "the follow-up waits for a successful scan.")
        return "deferred", "legacy_mailbox", False

    attach = bool(getattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True))
    subject, body, problems = _day4_copy(lead, today, attach)
    if problems:
        error = _err("Not sent. Day 4 copy: " + "; ".join(problems) + ".")
        store.update_lead(lead_id, only_if_status=("sent_1",), only_if_updated_at=lead.get("updated_at"),
                          status="failed", last_error=error)
        print(f"[Outreach] follow-up to lead {lead_id} not sent: {error}")
        return "failed", "copy", False
    pdf_path = None
    if attach:
        pdf_path = service.pdf_file(lead_id)
        if not pdf_path:
            store.update_lead(lead_id, only_if_status=("sent_1",), only_if_updated_at=lead.get("updated_at"),
                              status="failed",
                              last_error="Not sent: the audit PDF is missing or changed since it was queued.")
            print(f"[Outreach] follow-up to lead {lead_id} not sent: the PDF is missing or changed")
            return "failed", "pdf", False

    try:
        send_guard.check(sender.from_email, email, kind="followup", reply_to=getattr(sender, "reply_to", None))
    except send_guard.SendRefused as e:
        print(f"[Outreach] follow-ups stopped before lead {lead_id}: {e.message}")
        return "deferred", e.code, False

    # The reply scan and the checks above take time: the hours and the
    # window are checked again as of now, right before the claim.
    at = clock.now() if clock is not None else now
    if not in_sending_hours(at):
        print(f"[Outreach] follow-ups stopped before lead {lead_id}: outside 09:00 to 19:00 IST on a weekday")
        return "deferred", "outside_hours", False
    if _past_window(lead, at):
        _stop(lead, "inactive", inactive_reason=_inactive_window())
        return "inactive", "window", False

    if not store.update_lead(lead_id, only_if_status=("sent_1",), only_if_updated_at=lead.get("updated_at"),
                             only_if_active=True, status="sending_2"):
        return "skipped", "changed", False

    try:
        message_id = sender.send_followup_message(email, subject, body, lead["touch1_message_id"],
                                                  pdf_path=pdf_path, pdf_name=_pdf_name(lead) if pdf_path else None)
    except send_guard.SendRefused as e:
        store.update_lead(lead_id, only_if_status=("sending_2",), status="sent_1")
        print(f"[Outreach] follow-ups stopped at lead {lead_id}: {e.message}")
        return "deferred", e.code, False
    except DeliveryUnknownError as e:
        mid = getattr(e, "message_id", "") or ""
        history_id, log_error = _log_with_retry(lead, sender, subject, body, mid, delivery_status="unknown")
        if history_id is None:
            print(f"[Outreach] WARNING: could not log the delivery unknown follow-up to lead {lead_id}: {log_error}")
        store.update_lead(lead_id, only_if_status=("sending_2",) + runner._SETTLED_ELSEWHERE,
                          status="check_delivery", touch2_history_id=history_id, last_error=_err(str(e)))
        print(f"[Outreach] DELIVERY UNKNOWN for the follow-up to lead {lead_id} ({email}): {e}. "
              "Check the Sent folder; it will not be sent again.")
        return "check_delivery", "delivery_unknown", True
    except NotDeliveredError as e:
        error = _err(str(e) or type(e).__name__)
        store.update_lead(lead_id, only_if_status=("sending_2",), status="failed", last_error=error)
        print(f"[Outreach] follow-up to lead {lead_id} not delivered: {error}")
        return "failed", error, True
    except Exception as e:
        error = _err(str(e) or type(e).__name__)
        store.update_lead(lead_id, only_if_status=("sending_2",), status="failed", last_error=error)
        print(f"[Outreach] follow-up to lead {lead_id} failed: {error}")
        return "failed", error, True
    if not message_id:
        store.update_lead(lead_id, only_if_status=("sending_2",), status="unsubscribed",
                          last_error="On the suppression list, so the follow-up was not sent.")
        return "stopped", "suppressed", False

    sent_at = datetime.now(timezone.utc)
    history_id, log_error = _log_with_retry(lead, sender, subject, body, message_id)
    if history_id is None:
        store.update_lead(lead_id, only_if_status=("sending_2",) + runner._SETTLED_ELSEWHERE,
                          status="check_delivery", touch2_sent_at=_sql(sent_at),
                          last_error=_err(f"Follow-up sent (Message-ID {message_id}) but the History row could "
                                          f"not be written ({log_error}). Do not resend; add it to History by hand."))
        print(f"[Outreach] WARNING: follow-up to lead {lead_id} sent but History could not be written: {log_error}")
        return "check_delivery", "history_failed", True
    if not store.update_lead(lead_id, only_if_status=("sending_2",) + runner._SETTLED_ELSEWHERE, status="inactive",
                             touch2_sent_at=_sql(sent_at), touch2_history_id=history_id,
                             inactive_reason=INACTIVE_DONE, last_error=None):
        print(f"[Outreach] WARNING: follow-up to lead {lead_id} sent (History {history_id}) but the lead changed")
    print(f"[Outreach] day 4 follow-up sent to {email} from {sender.from_email} (lead {lead_id}"
          f"{', PDF attached' if pdf_path else ''})")
    return "sent", "", True


# ---------------------------------------------------------------- the run

def run_due_followups(*, now: datetime | None = None, sender=None, check_replies_fn=None,
                      sleep=time.sleep, rng=random.uniform) -> dict:
    """Send every due follow-up (blocking; the scheduler calls it directly,
    the app through a thread). Returns {"skipped": "paused" | "weekend" |
    "reply_check_failed" | "busy" | None, "stop": why the run stopped early,
    "sent", "stopped" (a reply, bounce or opt out ended the sequence),
    "inactive", "failed", "deferred" (left for the next run),
    "check_delivery": lead ids}. Never raises for one lead's failure."""
    now = _utc(now)
    result = _blank()
    result["started_at"] = datetime.now(timezone.utc).isoformat()
    try:
        if send_guard.is_paused():
            result["skipped"] = "paused"
        elif now.astimezone(IST).weekday() >= 5:
            result["skipped"] = "weekend"
        elif not in_sending_hours(now):
            result["skipped"] = "outside_hours"
        else:
            # The pre send scan is incremental: from each mailbox's last
            # successful scan minus a day (the full lookback the first time),
            # but never starting later than a day before the earliest due
            # lead's day 1 send, so no reply to a due lead is outside it.
            earliest = _earliest_day1(now)
            check = check_replies_fn or (
                lambda: reply_checker.check_replies(incremental=True, since_at_most=earliest))
            _run(result, _Clock(now, sleep), sender, check, rng)
    except Exception as e:
        result["stop"] = result["stop"] or "error"
        result["reason"] = _err(f"{type(e).__name__}: {e}")
        print(f"[Outreach] follow-up run stopped by an error: {result['reason']}")
    finally:
        result["finished_at"] = datetime.now(timezone.utc).isoformat()
        _save_last_run(result)
    print(f"[Outreach] follow-up run: skipped={result['skipped']} stop={result['stop']} "
          f"sent={len(result['sent'])} stopped={len(result['stopped'])} inactive={len(result['inactive'])} "
          f"failed={len(result['failed'])} deferred={len(result['deferred'])}")
    return result


def _earliest_day1(now: datetime) -> datetime | None:
    """The earliest touch1_sent_at (aware UTC) among the leads due now, or
    None."""
    times = []
    try:
        for lead in store.due_followups(now):
            sent = _parse(lead.get("touch1_sent_at"))
            if sent is not None:
                times.append(sent)
    except Exception as e:
        print(f"[Outreach] could not read the due leads' day 1 times: {e}")
    return min(times) if times else None


def _settle_crash(lead_id: int, error: Exception) -> None:
    """An unexpected error while handling one follow-up. A lead left in
    sending_2 may have reached the transport: check_delivery, never resent."""
    lead = store.get_lead(lead_id) or {}
    if lead.get("status") == "sending_2":
        store.update_lead(lead_id, only_if_status=("sending_2",), status="check_delivery",
                          last_error=_err(f"The follow-up run crashed after this lead was claimed "
                                          f"({type(error).__name__}: {error}); it may have been sent. Check the "
                                          "outreach mailbox's Sent folder. It is never sent again automatically."))


def _run(result: dict, clock: "_Clock", sender, check, rng) -> None:
    now = clock.now()
    sleep = clock.sleep
    try:
        runner.reset_interrupted()
    except Exception as e:
        print(f"[Outreach] could not settle interrupted sends: {e}")
    due = store.due_followups(now)
    to_send = []
    for lead in due:
        if _past_window(lead, now):
            if _stop(lead, "inactive", inactive_reason=_inactive_window()):
                result["inactive"].append(lead["id"])
                print(f"[Outreach] lead {lead['id']} passed day {last_day_number()} without its follow-up; "
                      "inactive")
        else:
            to_send.append(lead["id"])
    if not to_send:
        return

    batch_id = _acquire_lease()
    if batch_id is None:
        result["skipped"] = "busy"
        result["reason"] = "A day 1 batch or another follow-up run is sending; nothing was sent."
        result["deferred"] = list(to_send)
        return
    try:
        if sender is None:
            from emailer import get_sender
            sender = get_sender()
        attempted = False
        gap_due = False
        consecutive = 0
        for index, lead_id in enumerate(to_send):
            rest = to_send[index:]
            if gap_due:
                if not _gap(sleep, rng, batch_id):
                    result["stop"], result["deferred"] = "lease_lost", result["deferred"] + rest
                    break
                gap_due = False
            if not runner.lease_held(batch_id):
                result["stop"], result["deferred"] = "lease_lost", result["deferred"] + rest
                break
            if not in_sending_hours(clock.now()):
                result["stop"], result["deferred"] = "outside_hours", result["deferred"] + rest
                print("[Outreach] follow-ups stopped: outside 09:00 to 19:00 IST on a weekday")
                break
            # Replies, immediately before this send, with the lease kept fresh.
            summary, why, lease_lost = _scan_holding_lease(check, batch_id)
            if lease_lost:
                result["stop"], result["deferred"] = "lease_lost", result["deferred"] + rest
                print("[Outreach] follow-ups stopped: another process took the lease during the reply scan")
                break
            if summary is None:
                if not result["sent"] and not attempted:
                    result["skipped"] = "reply_check_failed"
                result["stop"], result["reason"] = "reply_check_failed", why
                result["deferred"] += rest
                print(f"[Outreach] follow-ups not sent: {why}")
                break
            try:
                kind, detail, reached = _followup_one(lead_id, sender, clock.now(), summary, clock=clock)
            except Exception as e:
                print(f"[Outreach] follow-up to lead {lead_id} crashed: {type(e).__name__}: {e}")
                _settle_crash(lead_id, e)
                if (store.get_lead(lead_id) or {}).get("status") == "check_delivery":
                    result["check_delivery"].append(lead_id)
                result["stop"], result["reason"] = "error", _err(f"{type(e).__name__}: {e}")
                result["deferred"] += to_send[index + 1:]
                break
            attempted = attempted or reached
            try:
                if runner._heartbeat(batch_id) == 0:
                    result["stop"] = "lease_lost"
            except Exception as e:
                print(f"[Outreach] follow-up lease heartbeat failed: {e}")
            if kind == "sent":
                result["sent"].append(lead_id)
                consecutive = 0
            elif kind == "failed":
                result["failed"].append(lead_id)
                consecutive = consecutive + 1 if reached else consecutive
            elif kind == "stopped":
                result["stopped"].append(lead_id)
            elif kind == "inactive":
                result["inactive"].append(lead_id)
            elif kind == "check_delivery":
                result["check_delivery"].append(lead_id)
                result["stop"] = detail
                result["deferred"] += to_send[index + 1:]
                break
            elif kind == "deferred":
                if detail == "legacy_mailbox":
                    result["deferred"].append(lead_id)
                else:  # a guard refusal: pause, sender or a cap
                    result["stop"] = detail
                    result["deferred"] += rest
                    break
            gap_due = gap_due or reached
            if result["stop"] == "lease_lost":
                result["deferred"] += to_send[index + 1:]
                break
            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                result["stop"] = "repeated_failures"
                result["deferred"] += to_send[index + 1:]
                break
    finally:
        try:
            _release(batch_id, result)
        except Exception as e:
            print(f"[Outreach] could not release the follow-up lease: {e}")


# ---------------------------------------------------------------- views

def _save_last_run(result: dict) -> None:
    try:
        db.set_setting(LAST_RUN_KEY, json.dumps(result))
    except Exception as e:
        print(f"[Outreach] could not record the follow-up run: {e}")


def last_run() -> dict | None:
    """The last follow-up run's result (from any process), or None."""
    try:
        raw = db.get_setting(LAST_RUN_KEY)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def followup_queue(now: datetime | None = None) -> list[dict]:
    """Leads waiting for their follow-up (sent_1, not archived) and any being
    sent, soonest due first, for the UI: due now, the last day it may go out,
    and whether that day has passed."""
    now = _utc(now)
    rows = []
    for lead in store.list_leads(status="sent_1") + store.list_leads(status="sending_2"):
        due_at = _parse(lead.get("touch2_due_at"))
        last = last_day(lead)
        rows.append({
            "id": lead["id"], "company": lead.get("company"), "email": lead.get("email"),
            "instagram_handle": lead.get("instagram_handle"), "geography": lead.get("geography"),
            "status": lead.get("status"), "status_label": service.STATUS_LABELS.get(lead.get("status")),
            "touch1_sent_at": lead.get("touch1_sent_at"), "touch2_due_at": lead.get("touch2_due_at"),
            "due": bool(due_at and due_at <= now), "abandon_after": last.isoformat() if last else None,
            "past_window": _past_window(lead, now), "last_error": lead.get("last_error"),
            "attach_pdf": bool(getattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True)),
        })
    rows.sort(key=lambda r: (r["touch2_due_at"] or "", r["id"]))
    return rows
