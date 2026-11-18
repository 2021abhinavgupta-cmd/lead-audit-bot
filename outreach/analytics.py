"""
Weekly outreach analytics (Task 10, spec section 11).

One row per sending week (Monday 00:00 Asia/Kolkata, the same week the send
caps use, emailer/send_guard.week_start_utc), newest first:

- sent: day 1 outreach sends (email_history variant outreach-d1-*) in that
  week, including a "delivery unknown" send (it may have been delivered and
  the caps count it). Legacy, social and day 4 sends are not counted.
- replies: day 1 sends of that week whose lead sent at least one genuine reply
  (no auto reply, no bounce), whenever it arrived: replies are attributed to
  the week of the day 1 send (cohort), so a week's reply rate is comparable
  with the brief's "scale only after a reply rate above 10%". A reply to the
  day 4 counts for its day 1. Several replies from one lead count once.
- positive_replies: of those, the ones with a reply tagged Hot, Follow-up or
  Meeting booked (storage.db.POSITIVE_REPLY_TAGS); meetings_booked: tagged
  Meeting booked.
- reply_rate: replies / sent; positive_reply_rate: positive_replies / sent
  (both over ALL day 1 sends of the week, fractions to 4 places, None for a
  week with no sends).
- tracked_sends: day 1 sends that really carried the open tracking pixel
  (email_history.open_tracked, schema v26; sends logged before v26 are
  unknown and never count as tracked). opened: tracked sends with any non
  automated open; open_rate: opened / tracked_sends. Both None ("not
  tracked") for a week with no tracked send, whatever the tracking setting
  is now: an open rate is never computed over sends that had no pixel.
  Directional only (emailer/tracking.py).

A reply matched to a day 1 only by address (no outreach lead, no Message-ID)
counts only when it was recorded at or after that day 1 send.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from emailer import send_guard
from emailer.tracking import tracking_id_for
from storage import db

IST = ZoneInfo("Asia/Kolkata")
DAY1_VARIANT_PREFIX = "outreach-d1-"
DAY4_VARIANT = "outreach-d4"
MAX_WEEKS = 104


def open_tracking_on() -> bool:
    return bool(config.EMAIL_OPEN_TRACKING and config.APP_BASE_URL)


def _parse_utc(value) -> datetime | None:
    """email_history.timestamp ("YYYY-MM-DD HH:MM:SS", UTC) as naive UTC."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        at = datetime.fromisoformat(text.replace("T", " ").replace("Z", ""))
    except ValueError:
        return None
    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc).replace(tzinfo=None)
    return at


def _week_label(week_start_utc: datetime) -> str:
    """The IST calendar date of a week's Monday."""
    return week_start_utc.replace(tzinfo=timezone.utc).astimezone(IST).date().isoformat()


def _load() -> tuple[list, list, list, list]:
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        day1 = [dict(r) for r in conn.execute(
            "SELECT id, timestamp, target_email, message_id, COALESCE(open_tracked, 0) AS open_tracked "
            "FROM email_history WHERE variant LIKE ?",
            (DAY1_VARIANT_PREFIX + "%",))]
        day4 = [dict(r) for r in conn.execute(
            "SELECT id, message_id, followup_of FROM email_history WHERE variant = ?", (DAY4_VARIANT,))]
        leads = [dict(r) for r in conn.execute(
            "SELECT id, touch1_history_id FROM outreach_leads WHERE touch1_history_id IS NOT NULL")]
        replies = [dict(r) for r in conn.execute(
            "SELECT reply_message_id, timestamp, in_reply_to, target_email, from_email, tag, outreach_lead_id "
            "FROM email_replies WHERE COALESCE(is_auto, 0) = 0 AND COALESCE(is_bounce, 0) = 0")]
    finally:
        conn.close()
    return day1, day4, leads, replies


def _reply_outcomes(day1: list, day4: list, leads: list, replies: list) -> dict:
    """{day 1 history id: set of tags of its lead's genuine replies} for every
    day 1 send that got one. A reply is attributed by its outreach lead,
    else the Message-ID it answered (a day 4 counts for its day 1), else the
    newest day 1 send to the address it matched that went out at or before
    the reply was recorded."""
    day1_ids = {row["id"] for row in day1}
    by_msgid = {row["message_id"]: row["id"] for row in day1 if row.get("message_id")}
    for row in day4:
        if row.get("message_id") and row.get("followup_of") in day1_ids:
            by_msgid.setdefault(row["message_id"], row["followup_of"])
    by_address: dict = {}   # address -> [(sent at, history id)], newest first
    for row in sorted(day1, key=lambda r: (str(r.get("timestamp") or ""), r["id"]), reverse=True):
        address = (row.get("target_email") or "").strip().lower()
        sent_at = _parse_utc(row.get("timestamp"))
        if address and sent_at is not None:
            by_address.setdefault(address, []).append((sent_at, row["id"]))
    by_lead = {row["id"]: row["touch1_history_id"] for row in leads}

    outcomes: dict = {}
    for reply in replies:
        history_id = by_lead.get(reply.get("outreach_lead_id"))
        if history_id not in day1_ids:
            history_id = by_msgid.get(reply.get("in_reply_to") or "")
        if history_id is None:
            replied_at = _parse_utc(reply.get("timestamp"))
            candidates = by_address.get((reply.get("target_email") or "").strip().lower(), [])
            history_id = next((hid for sent_at, hid in candidates
                               if replied_at is not None and sent_at <= replied_at), None)
        if history_id is None:
            continue
        outcomes.setdefault(history_id, set()).add(reply.get("tag") or "")
    return outcomes


def _opened(day1: list) -> set:
    """Tracked day 1 history ids with at least one non automated open."""
    summary = db.get_open_summary()
    opened = set()
    for row in day1:
        if not row.get("open_tracked"):
            continue
        stats = summary.get(tracking_id_for(row.get("message_id") or ""))
        if stats and (stats.get("open_count") or 0) > 0:
            opened.add(row["id"])
    return opened


def weekly_table(*, weeks: int = 12, now: datetime | None = None) -> list[dict]:
    """The last `weeks` sending weeks (this one included), newest first, with
    the counts described in the module docstring. Weeks with no sends are
    included (zero rows), so the table has no gaps."""
    weeks = max(1, min(int(weeks), MAX_WEEKS))
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    current = send_guard.week_start_utc(now)
    # Week starts by IST calendar date, so a DST-free fixed offset is not
    # assumed (IST has none, but this stays correct regardless).
    starts = []
    local_monday = current.replace(tzinfo=timezone.utc).astimezone(IST)
    for i in range(weeks):
        start_local = (local_monday - timedelta(weeks=i))
        starts.append(start_local.astimezone(timezone.utc).replace(tzinfo=None))
    oldest = starts[-1]
    end = (local_monday + timedelta(weeks=1)).astimezone(timezone.utc).replace(tzinfo=None)

    day1, day4, leads, replies = _load()
    outcomes = _reply_outcomes(day1, day4, leads, replies)
    opened = _opened(day1)

    rows = {start: {"week_start_ist": _week_label(start), "sent": 0, "tracked_sends": 0, "opened": 0,
                    "open_rate": None, "replies": 0, "positive_replies": 0, "meetings_booked": 0,
                    "reply_rate": None, "positive_reply_rate": None}
            for start in starts}
    for send in day1:
        at = _parse_utc(send.get("timestamp"))
        if at is None or at < oldest or at >= end:
            continue
        start = send_guard.week_start_utc(at)
        row = rows.get(start)
        if row is None:
            continue
        row["sent"] += 1
        if send.get("open_tracked"):
            row["tracked_sends"] += 1
            if send["id"] in opened:
                row["opened"] += 1
        tags = outcomes.get(send["id"])
        if tags is not None:
            row["replies"] += 1
            if tags & set(db.POSITIVE_REPLY_TAGS):
                row["positive_replies"] += 1
            if "meeting_booked" in tags:
                row["meetings_booked"] += 1

    result = []
    for start in starts:
        row = rows[start]
        if row["sent"]:
            row["reply_rate"] = round(row["replies"] / row["sent"], 4)
            row["positive_reply_rate"] = round(row["positive_replies"] / row["sent"], 4)
        if row["tracked_sends"]:
            row["open_rate"] = round(row["opened"] / row["tracked_sends"], 4)
        else:
            row["opened"] = None
        result.append(row)
    return result
