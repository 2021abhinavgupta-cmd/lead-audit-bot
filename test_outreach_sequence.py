"""Day 4-5 follow-up (Task 9): touch 2 carries the numbered breakdown and the
stored audit PDF, threaded to day 1, then the lead goes Inactive; any reply
stops every touch (Replied - Manual); never a third email.

No network: the sender is a real BaseSender whose transport records the full
MIME message; the reply check is a fake (or the FakeIMAP of
test_reply_detection.py for the end to end test). Sleeps are recorded.
"""
import imaplib
import inspect
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

import app as app_module
import config
from emailer import reply_checker, send_guard
from emailer.base_sender import BaseSender
from emailer.smtp_sender import DeliveryUnknownError, RecipientRefusedError
from import_test_support import client_with_key, make_outreach_ready, use_temp_db
from outreach import audits, runner, sequence, service, store
from outreach import copy as outreach_copy
from reporting import report as reporting_report
from storage import db
from test_reply_detection import FakeIMAP, _raw

FROM = "kshitij@outreach-mmga.example"
FAKE_PDF = b"%PDF-1.4 fake audit"

# Day 1 went out Monday 16 Nov 2026, 10:00 IST: day 4 is Thursday 19 Nov.
TOUCH1_AT = datetime(2026, 11, 16, 4, 30, tzinfo=timezone.utc)
DUE_NOW = datetime(2026, 11, 19, 5, 0, tzinfo=timezone.utc)        # Thu 10:30 IST
BEFORE_DUE = datetime(2026, 11, 19, 4, 0, tzinfo=timezone.utc)     # Thu 09:30 IST
SATURDAY = datetime(2026, 11, 21, 5, 0, tzinfo=timezone.utc)
DAY_5_LATE = datetime(2026, 11, 20, 13, 0, tzinfo=timezone.utc)    # Fri 18:30 IST, day 5
DAY_8 = datetime(2026, 11, 23, 5, 0, tzinfo=timezone.utc)          # Mon 10:30 IST, day 8


class MimeSender(BaseSender):
    """A real BaseSender (guard, suppression, MIME build, retry) whose
    transport keeps the whole message."""

    provider_name = "fake"

    def __init__(self, from_email=FROM, fail=None, on_send=None):
        super().__init__(from_email=from_email, from_name="Kshitij", reply_to=from_email)
        self.sent = []
        self.fail = fail
        self.on_send = on_send

    def _transport_send(self, msg, to_email):
        if self.on_send:
            self.on_send(to_email)
        if self.fail is not None:
            raise self.fail
        self.sent.append({"to": to_email, "msg": msg})

    def check_quota(self):
        return {"Max24HourSend": 50.0, "SentLast24Hours": 0.0, "Remaining": 50.0}


class Sleeps:
    def __init__(self):
        self.delays = []

    def __call__(self, delay):
        self.delays.append(delay)


class ReplyCheck:
    """check_replies stand in: records the calls, marks the outreach scan as
    successful (as the real one does) unless told to fail."""

    def __init__(self, mailboxes=None, raises=None, on_call=None):
        self.calls = 0
        self.mailboxes = mailboxes or {"outreach": "ok"}
        self.raises = raises
        self.on_call = on_call

    def __call__(self):
        self.calls += 1
        if self.on_call:
            self.on_call(self.calls)
        if self.raises:
            raise self.raises
        for label, state in self.mailboxes.items():
            if state == "ok":
                reply_checker._record_scan_ok(label)
        return {"scanned": 0, "replies": 0, "mailboxes": dict(self.mailboxes)}


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "PDF_DIR", str(tmp_path / "outreach_pdfs"))
    monkeypatch.setattr(audits, "SHOTS_DIR", str(tmp_path / "outreach_shots"))
    make_outreach_ready(monkeypatch, FROM)
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True, raising=False)

    async def fake_render(html, margin_mm=0):
        return FAKE_PDF

    monkeypatch.setattr(reporting_report, "render_pdf", fake_render)
    monkeypatch.setattr("emailer.base_sender.time.sleep", lambda s: None)
    runner._reset_for_tests()
    sequence._reset_for_tests()
    yield tmp_path
    runner._reset_for_tests()
    sequence._reset_for_tests()


NAMES = [("Glow Co", "glowco"), ("Bloom Botanics", "bloombotanics"), ("Fern Studio", "fernstudio")]


def _today() -> date:
    return datetime.now(audits.IST).date()


def _audit(today):
    return {
        "auditor": "Claude", "audited_on": today.isoformat(),
        "brand_observation": "The bio link still opens the Diwali gift page, and the contact line is cut off.",
        "stat_choice": "last_post",
        "numbers": {"followers": 12400, "following": 310, "posts_count": 486, "posts_last_30_days": 2,
                    "median_likes": 85, "median_comments": 4,
                    "last_post_date": (today - timedelta(days=35)).isoformat()},
        "findings": [
            {"severity": "high", "label": "Bio link opens an old gift page",
             "detail": "Tapping the link in the bio lands on last season's gift page.",
             "why": "People who tap the link want the current range and find an old offer instead.",
             "fix": "Point the link at the current collection page."},
            {"severity": "medium", "label": "Contact line is cut off",
             "detail": "The phone line in the bio stops halfway.",
             "why": "A visitor who wants to call cannot see the whole number.",
             "fix": "Rewrite the contact line so it fits on one line."},
            {"severity": "low", "label": "Another account's reel in the grid",
             "detail": "A reel from a different account sits in the main grid.",
             "why": "Visitors may not know whose page they are on.",
             "fix": "Remove it from the grid or pin your own reels above it."},
        ],
    }


def _snapshot(handle):
    return {"platform": "instagram",
            "profile": {"platform": "instagram", "handle": handle, "analyzed": True, "activity_known": True,
                        "followers": 12000, "following": 300, "posts_count": 480, "posts_last_30_days": 9},
            "issues": [{"severity": "medium", "label": "Thin or empty bio", "detail": "The bio has one line."}]}


async def _queued(k: int) -> dict:
    today = _today()
    company, handle = NAMES[k]
    lead = service.create_from_payload({
        "company": company, "contact_name": "Asha Rao", "email": f"founder@{handle}.in",
        "instagram_handle": handle, "website": f"{handle}.in", "industry": "d2c_ecommerce",
        "geography": "india", "revenue_band": "under_5cr", "sells_d2c": True, "brand_visible": True,
        "source": "social", "auto_snapshot": _snapshot(handle)})
    clean, problems = audits.validate_manual_audit(_audit(today), lead=lead)
    assert not problems, problems
    audits.save_manual_audit(lead["id"], clean, auditor="Claude")
    queued = await service.queue(lead["id"], today)
    assert queued["status"] == "queued"
    return queued


async def _sent_1(k: int = 0, sent_at: datetime = TOUCH1_AT) -> dict:
    """A lead whose day 1 went out at `sent_at` (as runner._record_sent leaves it)."""
    lead = await _queued(k)
    msgid = f"<day1-{k}@outreach-mmga.example>"
    history_id = db.log_email(lead["company"], lead["website"], lead["email"], FROM, lead["subject_1"],
                              lead["body_1"], message_id=msgid, variant=lead["variant_1"])
    assert store.update_lead(lead["id"], status="sent_1", touch1_sent_at=sent_at.strftime("%Y-%m-%d %H:%M:%S"),
                             touch1_message_id=msgid, touch1_history_id=history_id,
                             touch2_due_at=runner.touch2_due_at(sent_at), batch_id=1, reached_transport=True)
    return store.get_lead(lead["id"])


def _history() -> list[dict]:
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM email_history ORDER BY id")]
    finally:
        conn.close()


def _run(sender, now=DUE_NOW, check=None, sleep=None):
    return sequence.run_due_followups(now=now, sender=sender, check_replies_fn=check or ReplyCheck(),
                                      sleep=sleep or Sleeps(), rng=lambda a, b: a)


def _pdf_parts(msg):
    return [p for p in msg.walk() if p.get_content_type() == "application/pdf"]


# ---------------------------------------------------------------- nothing sent

@pytest.mark.real_send_guard
async def test_paused_sends_nothing(env):
    await _sent_1()
    sender, check = MimeSender(), ReplyCheck()
    result = _run(sender, check=check)
    assert result["skipped"] == "paused"
    assert sender.sent == [] and check.calls == 0
    assert len(_history()) == 1


async def test_reply_check_failure_on_outreach_mailbox_sends_nothing(env):
    lead = await _sent_1()
    sender = MimeSender()
    result = _run(sender, check=ReplyCheck(mailboxes={"outreach": "error: x"}))
    assert result["skipped"] == "reply_check_failed"
    assert sender.sent == []
    assert store.get_lead(lead["id"])["status"] == "sent_1"


async def test_reply_check_raising_sends_nothing(env):
    lead = await _sent_1()
    sender = MimeSender()
    result = _run(sender, check=ReplyCheck(raises=Exception("imap down")))
    assert result["skipped"] == "reply_check_failed"
    assert sender.sent == [] and store.get_lead(lead["id"])["status"] == "sent_1"


async def test_stale_outreach_scan_sends_nothing(env, monkeypatch):
    """The summary says ok but outreach_replies_fresh disagrees: nothing goes."""
    lead = await _sent_1()
    monkeypatch.setattr(reply_checker, "outreach_replies_fresh", lambda *a, **k: False)
    sender = MimeSender()
    result = _run(sender)
    assert result["skipped"] == "reply_check_failed"
    assert sender.sent == [] and store.get_lead(lead["id"])["status"] == "sent_1"


async def test_weekend_sends_nothing(env):
    await _sent_1()
    sender, check = MimeSender(), ReplyCheck()
    result = _run(sender, now=SATURDAY, check=check)
    assert result["skipped"] == "weekend"
    assert sender.sent == [] and check.calls == 0


async def test_not_due_yet_sends_nothing_and_checks_no_mailbox(env):
    lead = await _sent_1()
    sender, check = MimeSender(), ReplyCheck()
    result = _run(sender, now=BEFORE_DUE, check=check)
    assert result["sent"] == [] and sender.sent == [] and check.calls == 0
    assert store.get_lead(lead["id"])["status"] == "sent_1"


# ---------------------------------------------------------------- the send

async def test_due_lead_gets_day4_threaded_with_pdf_and_becomes_inactive(env):
    lead = await _sent_1()
    sender, check = MimeSender(), ReplyCheck()
    result = _run(sender, check=check)
    assert result["sent"] == [lead["id"]] and result["skipped"] is None
    assert check.calls >= 1
    assert len(sender.sent) == 1
    msg = sender.sent[0]["msg"]
    assert msg["In-Reply-To"] == lead["touch1_message_id"]
    assert lead["touch1_message_id"] in msg["References"]
    assert msg["Subject"] == f"Re: {lead['subject_1']}"
    assert msg.get_content_type() == "multipart/mixed"
    pdfs = _pdf_parts(msg)
    assert len(pdfs) == 1
    with open(lead["pdf_path"], "rb") as fh:
        assert pdfs[0].get_payload(decode=True) == fh.read() == FAKE_PDF
    plain = next(p for p in msg.walk() if p.get_content_type() == "text/plain").get_payload(decode=True).decode()
    assert outreach_copy.DAY4_PDF_LINE in plain and "1. " in plain

    rows = _history()
    assert len(rows) == 2
    row = rows[-1]
    assert row["variant"] == "outreach-d4"
    assert row["followup_of"] == lead["touch1_history_id"]
    assert row["message_id"] == msg["Message-ID"]
    assert row["sender_email"] == FROM and row["target_email"] == lead["email"]

    after = store.get_lead(lead["id"])
    assert after["status"] == "inactive"
    assert after["touch2_sent_at"] and after["touch2_history_id"] == row["id"]

    # never a third email
    sender2 = MimeSender()
    later = _run(sender2, now=DUE_NOW + timedelta(days=1))
    assert sender2.sent == [] and later["sent"] == []


async def test_queue_stores_the_day4_copy_checked_at_queue_time(env):
    lead = await _queued(0)
    assert lead["subject_2"] == f"Re: {lead['subject_1']}"
    assert outreach_copy.DAY4_PDF_LINE in lead["body_2"]
    manual = audits.get_audits(lead["id"])["manual"]
    allowed = outreach_copy.allowed_numbers_for(lead, manual, _today())
    assert outreach_copy.copy_problems(lead["subject_2"], lead["body_2"], allowed=allowed,
                                       max_words=100, numbered_points=True) == []
    service.unqueue(lead["id"])
    assert store.get_lead(lead["id"])["body_2"] is None


async def test_flag_off_sends_no_pdf_and_no_pdf_line(env, monkeypatch):
    lead = await _sent_1()
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", False)
    sender = MimeSender()
    result = _run(sender)
    assert result["sent"] == [lead["id"]]
    msg = sender.sent[0]["msg"]
    assert _pdf_parts(msg) == []
    assert msg.get_content_type() == "multipart/alternative"
    plain = next(p for p in msg.walk() if p.get_content_type() == "text/plain").get_payload(decode=True).decode()
    assert outreach_copy.DAY4_PDF_LINE not in plain
    assert "1. " in plain and "2. " in plain and "3. " in plain


async def test_old_audit_still_sends_the_stored_copy_without_rerendering(env, monkeypatch):
    lead = await _sent_1()
    calls = []
    monkeypatch.setattr(outreach_copy, "render_day4", lambda *a, **k: calls.append(1) or ("x", "y"))
    monkeypatch.setattr(config, "OUTREACH_AUDIT_MAX_AGE_DAYS", 1)
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("UPDATE outreach_audits SET audited_on = ? WHERE lead_id = ?",
                 ((_today() - timedelta(days=20)).isoformat(), lead["id"]))
    conn.commit()
    conn.close()
    sender = MimeSender()
    result = _run(sender, now=DUE_NOW)
    assert result["sent"] == [lead["id"]]
    assert calls == []
    assert sender.sent[0]["msg"]["Subject"] == lead["subject_2"]


async def test_stored_copy_failing_the_rules_now_marks_failed(env):
    lead = await _sent_1()
    store.update_lead(lead["id"], body_2=lead["body_2"] + "\n\nWe guarantee 3x growth.")
    sender = MimeSender()
    result = _run(sender)
    assert sender.sent == [] and lead["id"] in result["failed"]
    after = store.get_lead(lead["id"])
    assert after["status"] == "failed" and "Day 4 copy" in after["last_error"]


async def test_no_stored_copy_and_old_audit_marks_failed(env, monkeypatch):
    lead = await _sent_1()
    store.update_lead(lead["id"], subject_2=None, body_2=None)
    monkeypatch.setattr(config, "OUTREACH_AUDIT_MAX_AGE_DAYS", 1)
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("UPDATE outreach_audits SET audited_on = ? WHERE lead_id = ?",
                 ((DUE_NOW.date() - timedelta(days=20)).isoformat(), lead["id"]))
    conn.commit()
    conn.close()
    sender = MimeSender()
    result = _run(sender)
    assert sender.sent == [] and lead["id"] in result["failed"]
    assert store.get_lead(lead["id"])["status"] == "failed"


# ---------------------------------------------------------------- replies stop touches

async def test_genuine_reply_stops_followup_and_tags_replied_manual(env):
    lead = await _sent_1()
    db.log_reply("<reply@glowco.in>", lead["touch1_message_id"], lead["email"], lead["email"], "Re: hi")
    sender = MimeSender()
    result = _run(sender)
    assert sender.sent == []
    assert lead["id"] in result["stopped"]
    after = store.get_lead(lead["id"])
    assert after["status"] == "replied_manual" and after["replied_at"]
    assert len(_history()) == 1


async def test_reply_arriving_during_the_pre_send_scan_stops_the_send(env):
    lead = await _sent_1()

    def reply_lands(n):
        db.log_reply("<late@glowco.in>", lead["touch1_message_id"], lead["email"], lead["email"], "Re: hi")

    sender = MimeSender()
    result = _run(sender, check=ReplyCheck(on_call=reply_lands))
    assert sender.sent == [] and lead["id"] in result["stopped"]
    assert store.get_lead(lead["id"])["status"] == "replied_manual"


async def test_auto_reply_does_not_stop_followup(env):
    lead = await _sent_1()
    db.log_reply("<ooo@glowco.in>", lead["touch1_message_id"], lead["email"], lead["email"],
                 "Automatic reply: hi", is_auto=True)
    sender = MimeSender()
    result = _run(sender)
    assert result["sent"] == [lead["id"]] and len(sender.sent) == 1


async def test_bounce_marks_bounced_and_sends_nothing(env):
    lead = await _sent_1()
    db.log_reply("<dsn@google.com>", lead["touch1_message_id"], "mailer-daemon@googlemail.com", lead["email"],
                 "Delivery Status Notification (Failure)", is_bounce=True)
    sender = MimeSender()
    result = _run(sender)
    assert sender.sent == [] and lead["id"] in result["stopped"]
    assert store.get_lead(lead["id"])["status"] == "bounced"


async def test_suppressed_lead_is_unsubscribed_and_not_sent(env):
    lead = await _sent_1()
    db.add_suppression(lead["email"])
    sender = MimeSender()
    result = _run(sender)
    assert sender.sent == [] and lead["id"] in result["stopped"]
    assert store.get_lead(lead["id"])["status"] == "unsubscribed"


async def test_own_day1_does_not_block_but_another_send_does(env):
    a = await _sent_1(0)
    b = await _sent_1(1)
    db.log_email("Other", "x.in", b["email"], FROM, "Hello", "Body", message_id="<other@x>")
    sender = MimeSender()
    result = _run(sender)
    assert result["sent"] == [a["id"]]
    assert [s["to"] for s in sender.sent] == [a["email"]]
    after = store.get_lead(b["id"])
    assert after["status"] == "inactive" and "History" in (after["inactive_reason"] or "")


async def test_archived_lead_is_not_sent(env):
    lead = await _sent_1()
    store.archive(lead["id"], "other_off_target")
    sender = MimeSender()
    _run(sender)
    assert sender.sent == []
    assert store.get_lead(lead["id"])["status"] == "sent_1"


async def test_reply_checker_marks_outreach_lead_replied_manual(env, monkeypatch):
    lead = await _sent_1()
    FakeIMAP.messages = [_raw(**{
        "Message-ID": "<reply@glowco.in>", "In-Reply-To": lead["touch1_message_id"],
        "From": "Asha <founder@glowco.in>", "Subject": f"Re: {lead['subject_1']}"})]
    FakeIMAP.instances = []
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(config, "IMAP_USER", "", raising=False)
    monkeypatch.setattr(config, "IMAP_PASSWORD", "", raising=False)
    monkeypatch.setattr(reply_checker, "_mark_replied_in_sheet", lambda *a, **k: None)
    summary = reply_checker.check_replies()
    assert summary["mailboxes"] == {"outreach": "ok"} and summary["replies"] == 1
    after = store.get_lead(lead["id"])
    assert after["status"] == "replied_manual" and after["replied_at"]


async def test_reply_checker_marks_outreach_lead_bounced(env, monkeypatch):
    lead = await _sent_1()
    FakeIMAP.messages = [_raw(**{
        "Message-ID": "<dsn@google.com>", "In-Reply-To": lead["touch1_message_id"],
        "From": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
        "Subject": "Delivery Status Notification (Failure)"})]
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(config, "IMAP_USER", "", raising=False)
    monkeypatch.setattr(reply_checker, "_mark_replied_in_sheet", lambda *a, **k: None)
    reply_checker.check_replies()
    assert store.get_lead(lead["id"])["status"] == "bounced"


def test_mark_replied_and_bounced_touch_only_sequence_leads(env):
    a = store.create_lead({"email": "a@x.in", "instagram_handle": "ax", "status": "sent_1"})
    b = store.create_lead({"email": "A@X.in ", "instagram_handle": "ax2", "status": "inactive"})
    c = store.create_lead({"email": "a@x.in", "instagram_handle": "ax3", "status": "unsubscribed"})
    assert store.mark_replied("A@x.in", at="2026-11-19 05:00:00") == 2
    assert store.get_lead(a)["status"] == "replied_manual"
    assert store.get_lead(b)["status"] == "replied_manual"
    assert store.get_lead(c)["status"] == "unsubscribed"
    d = store.create_lead({"email": "d@x.in", "instagram_handle": "dx", "status": "sent_1"})
    assert store.mark_bounced("d@x.in") == 1 and store.get_lead(d)["status"] == "bounced"
    assert store.mark_bounced("nobody@x.in") == 0


# ---------------------------------------------------------------- PDF, window, caps

async def test_pdf_changed_on_disk_marks_failed_without_sending(env):
    lead = await _sent_1()
    with open(lead["pdf_path"], "wb") as fh:
        fh.write(b"%PDF-1.4 tampered")
    sender = MimeSender()
    result = _run(sender)
    assert sender.sent == [] and lead["id"] in result["failed"]
    after = store.get_lead(lead["id"])
    assert after["status"] == "failed" and "PDF" in after["last_error"]


async def test_after_day_5_marks_inactive_without_sending(env):
    """Owner decision 2026-11-18: the window ends on day 5 (was day 9)."""
    assert config.OUTREACH_FOLLOWUP_LAST_DAY == 5
    lead = await _sent_1()
    sender = MimeSender()
    result = _run(sender, now=DAY_8)  # Monday: day 6 and 7 were the weekend
    assert sender.sent == [] and lead["id"] in result["inactive"]
    after = store.get_lead(lead["id"])
    assert after["status"] == "inactive" and "day 5" in after["inactive_reason"]
    assert after["touch2_sent_at"] is None


async def test_day_5_still_sends_until_19_ist(env):
    lead = await _sent_1()
    sender = MimeSender()
    assert _run(sender, now=DAY_5_LATE)["sent"] == [lead["id"]]


async def test_the_last_day_is_configurable(env, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUP_LAST_DAY", 9)
    lead = await _sent_1()
    sender = MimeSender()
    assert _run(sender, now=DAY_8)["sent"] == [lead["id"]]


async def test_day_4_on_saturday_and_day_5_on_sunday_is_skipped(env):
    # day 1 Wednesday 18 Nov: day 4 Saturday, day 5 Sunday, so no weekday in the window
    lead = await _sent_1(sent_at=datetime(2026, 11, 18, 4, 30, tzinfo=timezone.utc))
    sender = MimeSender()
    result = _run(sender, now=DAY_8)
    assert sender.sent == [] and lead["id"] in result["inactive"]
    assert store.get_lead(lead["id"])["status"] == "inactive"


async def test_day_4_on_sunday_goes_on_monday_day_5(env):
    # day 1 Thursday 19 Nov: day 4 Sunday 22, day 5 Monday 23
    lead = await _sent_1(sent_at=datetime(2026, 11, 19, 4, 30, tzinfo=timezone.utc))
    sender = MimeSender()
    assert _run(sender, now=DAY_8)["sent"] == [lead["id"]]


async def test_followup_queue_shows_day_5_as_the_last_day(env):
    lead = await _sent_1()
    [row] = sequence.followup_queue(now=DUE_NOW)
    assert row["id"] == lead["id"] and row["abandon_after"] == "2026-11-20"


@pytest.mark.real_send_guard
async def test_weekly_cap_defers_remaining(env):
    db.set_setting("sending_paused", "0")
    a = await _sent_1(0)
    b = await _sent_1(1)
    send_guard.set_weekly_cap(3)  # two day 1 rows this week, one follow-up fits
    sender = MimeSender()
    result = _run(sender)
    assert len(result["sent"]) == 1 and len(sender.sent) == 1
    deferred = [x for x in (a["id"], b["id"]) if x not in result["sent"]]
    assert result["deferred"] == deferred
    assert store.get_lead(deferred[0])["status"] == "sent_1"


async def test_gap_between_two_sends(env, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_SEND_GAP_MIN_S", 60)
    monkeypatch.setattr(config, "OUTREACH_SEND_GAP_MAX_S", 240)
    await _sent_1(0)
    await _sent_1(1)
    sleeps = Sleeps()
    result = _run(MimeSender(), sleep=sleeps)
    assert len(result["sent"]) == 2
    assert sum(sleeps.delays) >= 60


# ---------------------------------------------------------------- transport outcomes

async def test_delivery_unknown_goes_to_check_delivery_and_is_never_resent(env):
    lead = await _sent_1()
    err = DeliveryUnknownError("dropped after DATA")
    sender = MimeSender(fail=err)
    result = _run(sender)
    assert lead["id"] in result["failed"] or lead["id"] in result.get("check_delivery", [])
    after = store.get_lead(lead["id"])
    assert after["status"] == "check_delivery"
    row = _history()[-1]
    assert row["variant"] == "outreach-d4" and row["delivery_status"] == "unknown"
    assert row["followup_of"] == lead["touch1_history_id"]
    sender2 = MimeSender()
    _run(sender2, now=DUE_NOW + timedelta(hours=1))
    assert sender2.sent == []


async def test_refused_recipient_marks_failed(env):
    lead = await _sent_1()
    sender = MimeSender(fail=RecipientRefusedError("550 no such user"))
    result = _run(sender)
    assert lead["id"] in result["failed"]
    after = store.get_lead(lead["id"])
    assert after["status"] == "failed" and "550" in after["last_error"]
    assert len(_history()) == 1


async def test_failed_followup_cannot_be_retried_as_day1(env):
    lead = await _sent_1()
    _run(MimeSender(fail=RecipientRefusedError("550 no such user")))
    with pytest.raises(service.FlowError) as raised:
        await runner.retry_failed(lead["id"], _today())
    assert raised.value.detail["code"] == "may_have_been_sent"


# ---------------------------------------------------------------- one sender at a time

async def test_live_batch_lease_blocks_the_followup_run(env):
    lead = await _sent_1()
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("INSERT INTO outreach_batches (geography, lead_ids_json, status, heartbeat_at) "
                 "VALUES ('india', '[]', 'running', ?)", (runner._stamp(),))
    conn.commit()
    conn.close()
    sender = MimeSender()
    result = _run(sender)
    assert result["skipped"] == "busy" and sender.sent == []
    assert store.get_lead(lead["id"])["status"] == "sent_1"


async def test_followup_run_holds_the_lease_against_a_day1_batch(env):
    lead = await _sent_1()
    q = await _queued(1)
    seen = {}

    def during_send(_to):
        try:
            runner._validate([q["id"]], MimeSender())
            seen["refused"] = False
        except service.FlowError as e:
            seen["refused"] = e.detail["code"]

    sender = MimeSender(on_send=during_send)
    _run(sender)
    assert seen["refused"] == "batch_running"
    # released after the run
    conn = sqlite3.connect(db.DB_PATH)
    try:
        assert conn.execute("SELECT COUNT(*) FROM outreach_batches WHERE status = 'running'").fetchone()[0] == 0
    finally:
        conn.close()
    assert store.get_lead(lead["id"])["status"] == "inactive"


async def test_lead_claimed_elsewhere_is_not_sent(env, monkeypatch):
    lead = await _sent_1()
    original = store.update_lead

    def racing_update(lead_id, **kw):
        if kw.get("status") == "sending_2":
            original(lead_id, last_error="touched by another process")
        return original(lead_id, **kw)

    monkeypatch.setattr(store, "update_lead", racing_update)
    sender = MimeSender()
    result = _run(sender)
    assert sender.sent == [] and result["sent"] == []


async def test_interrupted_sending_2_is_settled_never_resent(env, monkeypatch):
    lead = await _sent_1()
    store.update_lead(lead["id"], status="sending_2")
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("UPDATE outreach_leads SET updated_at = '2026-01-01 00:00:00.000000' WHERE id = ?", (lead["id"],))
    conn.commit()
    conn.close()
    runner.reset_interrupted()
    after = store.get_lead(lead["id"])
    # it may have reached the transport: never resent, settled for a manual check
    assert after["status"] == "check_delivery" and "follow-up" in after["last_error"].lower()

    lead2 = await _sent_1(1)
    store.update_lead(lead2["id"], status="sending_2")
    db.log_email("x", "x", lead2["email"], FROM, "Re: x", "b", message_id="<d4@x>", variant="outreach-d4",
                 followup_of=lead2["touch1_history_id"])
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("UPDATE outreach_leads SET updated_at = '2026-01-01 00:00:00.000000' WHERE id = ?", (lead2["id"],))
    conn.commit()
    conn.close()
    runner.reset_interrupted()
    assert store.get_lead(lead2["id"])["status"] == "check_delivery"


# ---------------------------------------------------------------- queue view, routes

async def test_followup_queue_lists_due_and_upcoming(env):
    a = await _sent_1(0)
    b = await _sent_1(1, sent_at=TOUCH1_AT + timedelta(days=1))
    rows = sequence.followup_queue(now=DUE_NOW)
    by_id = {r["id"]: r for r in rows}
    assert by_id[a["id"]]["due"] is True
    assert by_id[b["id"]]["due"] is False
    assert by_id[a["id"]]["abandon_after"]


async def test_followup_routes(env, monkeypatch):
    await _sent_1()
    ran = []

    def fake_run(**kw):
        ran.append(kw)
        result = {"skipped": None, "sent": [1], "stopped": [], "inactive": [], "failed": [], "deferred": []}
        sequence._save_last_run(result)  # as the real run does
        return result

    monkeypatch.setattr(sequence, "run_due_followups", fake_run)
    with client_with_key(monkeypatch) as client:
        r = client.get("/api/outreach/followups")
        assert r.status_code == 200 and len(r.json()["followups"]) == 1
        r = client.post("/api/outreach/followups/run")
        assert r.status_code == 202 or r.status_code == 200
        for _ in range(50):
            last = client.get("/api/outreach/followups/last-run").json()
            if not last.get("running") and last.get("result"):
                break
            import time
            time.sleep(0.05)
        assert last["result"]["sent"] == [1]
    assert len(ran) == 1


async def test_followup_run_route_refuses_while_running(env, monkeypatch):
    monkeypatch.setattr(sequence, "_route_running", True)
    with client_with_key(monkeypatch) as client:
        r = client.post("/api/outreach/followups/run")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "followups_running"


def test_followup_routes_need_the_api_key(env, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_module.config, "API_KEY", "secret-key")
    with TestClient(app_module.app, raise_server_exceptions=False) as client:
        assert client.get("/api/outreach/followups").status_code in (401, 403)
        assert client.post("/api/outreach/followups/run").status_code in (401, 403)


# ---------------------------------------------------------------- BaseSender

def test_followup_without_pdf_is_unchanged(env):
    sender = MimeSender()
    msg = sender._build_followup_message("lead@shop.in", "Re: Hello", "Body text", "<orig@x>")
    assert msg.get_content_type() == "multipart/alternative"
    assert [p.get_content_type() for p in msg.get_payload()] == ["text/plain", "text/html"]
    assert msg["In-Reply-To"] == "<orig@x>" and msg["References"] == "<orig@x>"
    assert sender.send_followup("lead@shop.in", "Hello", "Body text", "<orig@x>") is True
    assert sender.sent[0]["msg"]["Subject"] == "Re: Hello"


def test_followup_with_pdf_is_mixed_alternative_plus_pdf(env, tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(FAKE_PDF)
    sender = MimeSender()
    msg = sender._build_followup_message("lead@shop.in", "Re: Hello", "Body", "<orig@x>",
                                         pdf_path=str(pdf), pdf_name="Audit.pdf")
    assert msg.get_content_type() == "multipart/mixed"
    parts = msg.get_payload()
    assert [p.get_content_type() for p in parts] == ["multipart/alternative", "application/pdf"]
    assert parts[1].get_filename() == "Audit.pdf" and parts[1].get_payload(decode=True) == FAKE_PDF
    assert msg["In-Reply-To"] == "<orig@x>"


def test_send_followup_message_returns_the_message_id(env):
    sender = MimeSender()
    mid = sender.send_followup_message("lead@shop.in", "Re: Hello", "Body", "<orig@x>")
    assert mid and mid == sender.sent[0]["msg"]["Message-ID"]
    db.add_suppression("gone@shop.in")
    assert sender.send_followup_message("gone@shop.in", "Re: Hello", "Body", "<orig@x>") is False


def test_send_followup_message_raises_on_transport_failure(env):
    sender = MimeSender(fail=RecipientRefusedError("550"))
    with pytest.raises(RecipientRefusedError):
        sender.send_followup_message("lead@shop.in", "Re: Hello", "Body", "<orig@x>")


@pytest.mark.real_send_guard
def test_send_followup_message_goes_through_the_guard(env):
    sender = MimeSender()
    with pytest.raises(send_guard.SendRefused) as raised:
        sender.send_followup_message("lead@shop.in", "Re: Hello", "Body", "<orig@x>")
    assert raised.value.code == "sending_paused" and sender.sent == []


# ---------------------------------------------------------------- scheduler, poller

def test_scheduler_no_longer_registers_old_drip_or_batch():
    import scheduler
    source = inspect.getsource(scheduler)
    assert "run_followups_weekdays" not in source and "run_batch_weekdays" not in source
    assert "run_followups(" not in source and "run_batch(" not in source
    assert "outreach_followups_weekdays" in source
    start = inspect.getsource(scheduler.start_scheduler)
    assert start.index("check_replies_weekdays") < start.index("outreach_followups_weekdays")
    import main
    assert callable(main.run_batch) and not hasattr(main, "run_followups")


def test_scheduler_followup_job_never_raises(monkeypatch):
    import scheduler
    monkeypatch.setattr(sequence, "run_due_followups", lambda **k: (_ for _ in ()).throw(RuntimeError("x")))
    scheduler._safe_outreach_followups()


async def test_reply_poller_disabled_when_minutes_zero_or_imap_missing(env, monkeypatch):
    calls = []

    async def no_sleep(_s):
        raise AssertionError("must not wait when disabled")

    monkeypatch.setattr(config, "REPLY_POLL_MINUTES", 0, raising=False)
    await app_module._reply_poller(check=lambda: calls.append(1), sleep=no_sleep)
    monkeypatch.setattr(config, "REPLY_POLL_MINUTES", 15, raising=False)
    monkeypatch.setattr(config, "OUTREACH_IMAP_PASSWORD", "", raising=False)
    monkeypatch.setattr(config, "OUTREACH_SMTP_PASSWORD", "", raising=False)
    await app_module._reply_poller(check=lambda: calls.append(1), sleep=no_sleep)
    assert calls == []
    assert config.REPLY_POLL_MINUTES == 15


async def test_reply_poller_scans_every_n_minutes_and_never_raises(env, monkeypatch):
    import asyncio
    monkeypatch.setattr(config, "REPLY_POLL_MINUTES", 15, raising=False)
    calls, waits = [], []

    def check():
        calls.append(1)
        raise Exception("imap down")

    async def sleep(s):
        waits.append(s)
        if len(waits) >= 3:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await app_module._reply_poller(check=check, sleep=sleep)
    assert waits[0] == 15 * 60 and len(calls) == 2


def test_v24_adds_the_stored_day4_copy_and_is_rerunnable(env):
    conn = sqlite3.connect(db.DB_PATH)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(outreach_leads)")}
        assert {"subject_2", "body_2"} <= cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 24
        conn.execute("PRAGMA user_version = 23")
        conn.commit()
    finally:
        conn.close()
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 24
    finally:
        conn.close()


# ================================================================ Task 9 review fixes

def _running_followup_lease() -> int | None:
    conn = sqlite3.connect(db.DB_PATH)
    try:
        row = conn.execute("SELECT id FROM outreach_batches WHERE geography = 'followup' AND status = 'running'"
                           ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _lease_row(batch_id) -> dict:
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM outreach_batches WHERE id = ?", (batch_id,)).fetchone())
    finally:
        conn.close()


# ---- 1 lease across the reply scan, incremental scan

async def test_lease_lost_during_the_reply_scan_sends_nothing(env):
    lead = await _sent_1()

    def taken_over(_n):
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("UPDATE outreach_batches SET status = 'interrupted' WHERE id = ?", (_running_followup_lease(),))
        conn.commit()
        conn.close()

    sender = MimeSender()
    result = _run(sender, check=ReplyCheck(on_call=taken_over))
    assert result["stop"] == "lease_lost" and sender.sent == []
    assert result["deferred"] == [lead["id"]]
    assert store.get_lead(lead["id"])["status"] == "sent_1"


async def test_the_lease_is_heartbeaten_while_a_slow_scan_runs(env, monkeypatch):
    await _sent_1()
    monkeypatch.setattr(runner, "_heartbeat_every", lambda: 0.05)
    seen = {}

    def slow_scan(_n):
        batch_id = _running_followup_lease()
        seen["before"] = _lease_row(batch_id)["heartbeat_at"]
        import threading
        threading.Event().wait(0.4)  # time.sleep is a no op in this module's env fixture
        seen["after"] = _lease_row(batch_id)["heartbeat_at"]

    sender = MimeSender()
    result = _run(sender, check=ReplyCheck(on_call=slow_scan))
    assert seen["after"] > seen["before"]
    assert len(result["sent"]) == 1


def _outreach_imap(monkeypatch, messages, imap_cls=None):
    cls = imap_cls or FakeIMAP
    cls.messages = list(messages)
    cls.instances = []
    monkeypatch.setattr(imaplib, "IMAP4_SSL", cls)
    monkeypatch.setattr(config, "IMAP_USER", "", raising=False)
    monkeypatch.setattr(config, "IMAP_PASSWORD", "", raising=False)
    monkeypatch.setattr(reply_checker, "_mark_replied_in_sheet", lambda *a, **k: None)
    return cls


def test_the_incremental_scan_looks_back_from_the_last_scan_minus_a_day(env, monkeypatch):
    imap = _outreach_imap(monkeypatch, [])
    monkeypatch.setattr(config, "REPLY_LOOKBACK_DAYS", 30)
    reply_checker.check_replies(incremental=True)  # no previous scan: the full lookback
    full = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%d-%b-%Y")
    assert full in imap.instances[-1].search_criteria
    db.set_setting(reply_checker.SCAN_KEY_PREFIX + "outreach",
                   (datetime.now(timezone.utc) - timedelta(days=2)).isoformat())
    reply_checker.check_replies(incremental=True)
    since = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%d-%b-%Y")
    assert since in imap.instances[-1].search_criteria
    reply_checker.check_replies()  # not incremental: the full lookback as before
    assert full in imap.instances[-1].search_criteria


async def test_the_followup_scan_is_incremental(env, monkeypatch):
    await _sent_1()
    calls = []

    def fake_check(**kw):
        calls.append(kw)
        reply_checker._record_scan_ok("outreach")
        return {"mailboxes": {"outreach": "ok"}}

    monkeypatch.setattr(reply_checker, "check_replies", fake_check)
    result = sequence.run_due_followups(now=DUE_NOW, sender=MimeSender(), sleep=Sleeps(), rng=lambda a, b: a)
    assert result["sent"] and calls and all(c.get("incremental") is True for c in calls)


# ---- 2 a failed message is not an ok scan

async def test_a_message_that_cannot_be_recorded_fails_the_mailbox_scan(env, monkeypatch):
    lead = await _sent_1()
    _outreach_imap(monkeypatch, [_raw(**{
        "Message-ID": "<reply@glowco.in>", "In-Reply-To": lead["touch1_message_id"],
        "From": "Asha <founder@glowco.in>", "Subject": "Re: hi"})])

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(reply_checker.db, "log_reply", broken)
    with pytest.raises(Exception, match="1 message"):
        reply_checker.check_replies()
    assert reply_checker.last_scan_at("outreach") is None
    sender = MimeSender()
    result = sequence.run_due_followups(now=DUE_NOW, sender=sender, sleep=Sleeps(), rng=lambda a, b: a)
    assert result["skipped"] == "reply_check_failed" and sender.sent == []


def test_failed_messages_are_reported_per_mailbox(env, monkeypatch):
    db.log_email("Acme", "acme.in", "lead@acme.in", FROM, "S", "B", message_id="<sent@x>")
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<r@acme.in>", "In-Reply-To": "<sent@x>",
                                         "From": "lead@acme.in", "Subject": "Re: S"})])
    monkeypatch.setattr(config, "IMAP_USER", "legacy@mmga.agency")
    monkeypatch.setattr(config, "IMAP_PASSWORD", "pw")
    monkeypatch.setattr(config, "IMAP_HOST", "imap.legacy.example")
    real = reply_checker._record_message
    state = {"n": 0}

    def fail_first(*a, **k):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("boom")
        return real(*a, **k)

    monkeypatch.setattr(reply_checker, "_record_message", fail_first)
    summary = reply_checker.check_replies()
    assert summary["mailboxes"]["outreach"].startswith("error: 1 message")
    assert summary["mailboxes"]["legacy"] == "ok"
    assert reply_checker.last_scan_at("outreach") is None


def test_a_locked_database_write_is_retried(env, monkeypatch):
    db.log_email("Acme", "acme.in", "lead@acme.in", FROM, "S", "B", message_id="<sent@x>")
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<r@acme.in>", "In-Reply-To": "<sent@x>",
                                         "From": "lead@acme.in", "Subject": "Re: S"})])
    real = db.log_reply
    state = {"n": 0}

    def locked_twice(*a, **k):
        state["n"] += 1
        if state["n"] <= 2:
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)

    monkeypatch.setattr(reply_checker.db, "log_reply", locked_twice)
    monkeypatch.setattr(reply_checker, "_LOCK_RETRY_DELAY_S", 0)
    summary = reply_checker.check_replies()
    assert summary["mailboxes"]["outreach"] == "ok" and summary["replies"] == 1
    assert db.has_genuine_reply_from("lead@acme.in")


# ---- 3 scheduler: twice a weekday, busy retries until 18:00 IST

class FakeScheduler:
    def __init__(self, *a, **k):
        self.jobs = []

    def add_job(self, func, trigger, name=None, **kw):
        self.jobs.append({"func": func, "trigger": trigger, "name": name, **kw})

    def start(self):
        pass


def test_the_followup_job_runs_twice_a_weekday(monkeypatch):
    import scheduler
    fake = FakeScheduler()
    monkeypatch.setattr(scheduler, "BlockingScheduler", lambda **k: fake)
    monkeypatch.setattr(scheduler, "_enforce_send_readiness", lambda: None)
    scheduler.start_scheduler()
    jobs = [j for j in fake.jobs if (j["name"] or "").startswith("outreach_followups_weekdays")]
    triggers = sorted(str(j["trigger"]) for j in jobs)
    assert len(jobs) == 2
    assert any("hour='10'" in t and "minute='30'" in t and "mon-fri" in t for t in triggers)
    assert any("hour='15'" in t and "minute='30'" in t and "mon-fri" in t for t in triggers)
    assert not any("run_batch" in (j["name"] or "") or "run_followups" in (j["name"] or "") for j in fake.jobs)


@pytest.mark.parametrize("ist_time,retries", [((11, 0), True), ((17, 40), True), ((17, 50), False)])
def test_a_busy_followup_run_is_retried_every_15_minutes_until_18(monkeypatch, ist_time, retries):
    import scheduler
    fake = FakeScheduler()
    now = datetime(2026, 11, 19, *ist_time, tzinfo=sequence.IST)
    monkeypatch.setattr(sequence, "run_due_followups", lambda **k: {"skipped": "busy"})
    scheduler._safe_outreach_followups(fake, now=lambda: now)
    if retries:
        [job] = fake.jobs
        assert job["trigger"].run_date == now + timedelta(minutes=15)
        assert job["name"] == "outreach_followups_retry"
    else:
        assert fake.jobs == []


def test_a_run_that_was_not_busy_is_not_retried(monkeypatch):
    import scheduler
    fake = FakeScheduler()
    monkeypatch.setattr(sequence, "run_due_followups", lambda **k: {"skipped": None, "sent": [1]})
    scheduler._safe_outreach_followups(fake, now=lambda: datetime(2026, 11, 19, 11, 0, tzinfo=sequence.IST))
    assert fake.jobs == []


# ---- 4 unthreaded replies from the lead's company domain

async def test_an_unthreaded_reply_from_the_lead_domain_stops_touches(env, monkeypatch):
    lead = await _sent_1()
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<x@glowco.in>", "From": "Ops <ops@glowco.in>",
                                         "Subject": "your email"})])
    summary = reply_checker.check_replies()
    assert summary["replies"] == 1
    assert store.get_lead(lead["id"])["status"] == "replied_manual"
    sender = MimeSender()
    assert _run(sender)["sent"] == [] and sender.sent == []


async def test_free_mail_domains_and_auto_replies_are_not_matched_by_domain(env, monkeypatch):
    lead = await _sent_1()
    store.update_lead(lead["id"], email="asha.glow@gmail.com")
    _outreach_imap(monkeypatch, [
        _raw(**{"Message-ID": "<a@gmail.com>", "From": "someone@gmail.com", "Subject": "hello"}),
    ])
    reply_checker.check_replies()
    assert store.get_lead(lead["id"])["status"] == "sent_1"

    lead2 = await _sent_1(1)
    _outreach_imap(monkeypatch, [
        _raw(**{"Message-ID": "<o@bloombotanics.in>", "From": "hr@bloombotanics.in",
                "Subject": "Out of Office: back Monday", "Auto-Submitted": "auto-replied"}),
    ])
    reply_checker.check_replies()
    assert store.get_lead(lead2["id"])["status"] == "sent_1"


def test_free_mail_list_covers_the_common_providers():
    for domain in ("gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "icloud.com",
                   "proton.me", "protonmail.com", "rediffmail.com", "live.com", "aol.com", "zohomail.com",
                   "zoho.com", "googlemail.com", "msn.com"):
        assert reply_checker.is_free_mail_domain(domain), domain
    assert not reply_checker.is_free_mail_domain("glowco.in")


# ---- 5 bounces without threading headers (DSN parsing)

class DsnIMAP(FakeIMAP):
    bodies: list = []

    def fetch(self, number, command):
        self.fetch_commands.append(command)
        if "TEXT" in command:
            return ("OK", [(f"{int(number)} (BODY[TEXT]".encode(), DsnIMAP.bodies[int(number) - 1]), b")"])
        return ("OK", [(f"{int(number)} (BODY[HEADER]".encode(), DsnIMAP.messages[int(number) - 1]), b")"])


def _dsn_body(recipient, original_msgid, action="failed", status="5.1.1") -> bytes:
    return (
        "--BOUNDARY\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n"
        f"Address not found\r\nYour message wasn't delivered to {recipient} because the address couldn't be "
        "found.\r\n\r\n"
        "--BOUNDARY\r\nContent-Type: message/delivery-status\r\n\r\n"
        "Reporting-MTA: dns; googlemail.com\r\nArrival-Date: Mon, 16 Nov 2026 04:30:12 -0800\r\n\r\n"
        f"Final-Recipient: rfc822; {recipient}\r\nAction: {action}\r\nStatus: {status}\r\n"
        "Remote-MTA: dns; mx.example.in\r\nDiagnostic-Code: smtp; 550-5.1.1 The email account that you tried "
        "to reach does not exist.\r\n\r\n"
        "--BOUNDARY\r\nContent-Type: message/rfc822\r\n\r\n"
        "From: Kshitij <kshitij@outreach-mmga.example>\r\n"
        f"To: {recipient}\r\nSubject: Glow Co, one thing I noticed\r\nMessage-ID: {original_msgid}\r\n\r\n"
        "--BOUNDARY--\r\n"
    ).encode()


def _dsn_headers(**extra) -> bytes:
    return _raw(**{"Message-ID": "<dsn-1@mx.google.com>",
                   "From": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                   "Subject": "Delivery Status Notification (Failure)",
                   "Content-Type": 'multipart/report; report-type=delivery-status; boundary="BOUNDARY"',
                   "Return-Path": "<>", **extra})


async def test_an_unthreaded_hard_bounce_marks_the_lead_bounced(env, monkeypatch):
    lead = await _sent_1()
    imap = _outreach_imap(monkeypatch, [_dsn_headers()], DsnIMAP)
    imap.bodies = [_dsn_body("founder@glowco.in", lead["touch1_message_id"])]
    summary = reply_checker.check_replies()
    assert summary["bounces"] == 1
    assert store.get_lead(lead["id"])["status"] == "bounced"
    assert db.has_bounce_for(lead["email"])
    sender = MimeSender()
    assert _run(sender)["sent"] == [] and sender.sent == []


async def test_a_delayed_delivery_notice_does_not_mark_bounced(env, monkeypatch):
    lead = await _sent_1()
    imap = _outreach_imap(monkeypatch, [_dsn_headers(Subject="Delivery Status Notification (Delay)")], DsnIMAP)
    imap.bodies = [_dsn_body("founder@glowco.in", lead["touch1_message_id"], action="delayed", status="4.4.1")]
    reply_checker.check_replies()
    assert store.get_lead(lead["id"])["status"] == "sent_1"


async def test_x_failed_recipients_alone_finds_the_bounced_address(env, monkeypatch):
    lead = await _sent_1()
    imap = _outreach_imap(monkeypatch, [_dsn_headers(**{"X-Failed-Recipients": "founder@glowco.in"})], DsnIMAP)
    imap.bodies = [b"This is the mail system. The message could not be delivered.\r\n"]
    reply_checker.check_replies()
    assert store.get_lead(lead["id"])["status"] == "bounced"


def test_parse_dsn_reads_recipients_status_and_original_message_id():
    parsed = reply_checker.parse_dsn(_dsn_body("a@b.in", "<orig@x>").decode(), {})
    assert parsed["recipients"] == ["a@b.in"] and "<orig@x>" in parsed["message_ids"]
    assert parsed["hard"] is True
    soft = reply_checker.parse_dsn(_dsn_body("a@b.in", "<orig@x>", "delayed", "4.4.1").decode(), {})
    assert soft["hard"] is False


# ---- 6 readiness: replies must land in the scanned mailbox

def test_readiness_refuses_a_reply_to_that_is_not_the_scanned_mailbox(env, monkeypatch):
    from emailer import outreach_config
    monkeypatch.setattr(config, "OUTREACH_REPLY_TO", "replies@outreach-mmga.example")
    problems = outreach_config.readiness()["problems"]
    assert any("not scanned" in p for p in problems)
    monkeypatch.setattr(config, "OUTREACH_IMAP_USER", "replies@outreach-mmga.example")
    assert not any("not scanned" in p for p in outreach_config.readiness()["problems"])
    monkeypatch.setattr(config, "OUTREACH_REPLY_TO", "")
    monkeypatch.setattr(config, "OUTREACH_IMAP_USER", "")
    assert not any("not scanned" in p for p in outreach_config.readiness()["problems"])


# ---- 7 sending hours, checked per send

@pytest.mark.parametrize("utc_hour,utc_min", [(14, 0), (3, 0)])  # 19:30 and 08:30 IST
async def test_outside_9_to_19_ist_nothing_is_sent(env, utc_hour, utc_min):
    await _sent_1()
    sender, check = MimeSender(), ReplyCheck()
    result = _run(sender, now=datetime(2026, 11, 19, utc_hour, utc_min, tzinfo=timezone.utc), check=check)
    assert result["skipped"] == "outside_hours" and sender.sent == [] and check.calls == 0


async def test_a_gap_crossing_19_ist_defers_the_rest(env, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_SEND_GAP_MIN_S", 240)
    monkeypatch.setattr(config, "OUTREACH_SEND_GAP_MAX_S", 240)
    a = await _sent_1(0)
    b = await _sent_1(1)
    late = datetime(2026, 11, 19, 13, 28, tzinfo=timezone.utc)  # 18:58 IST
    sender = MimeSender()
    result = _run(sender, now=late)
    assert result["sent"] == [a["id"]] and result["deferred"] == [b["id"]]
    assert result["stop"] == "outside_hours"
    assert store.get_lead(b["id"])["status"] == "sent_1"


async def test_the_run_route_obeys_the_sending_hours(env, monkeypatch):
    await _sent_1()
    sender = MimeSender()
    monkeypatch.setattr(sequence, "_utc", lambda when=None: datetime(2026, 11, 19, 14, 0, tzinfo=timezone.utc))
    result = sequence.run_due_followups(sender=sender, check_replies_fn=ReplyCheck(), sleep=Sleeps())
    assert result["skipped"] == "outside_hours" and sender.sent == []


# ---- 8 a crash between the transport and History

async def test_a_crash_after_the_transport_settles_check_delivery(env, monkeypatch):
    lead = await _sent_1()

    def crash(*a, **k):
        raise RuntimeError("bookkeeping crashed")

    monkeypatch.setattr(sequence, "_log_with_retry", crash)
    sender = MimeSender()
    result = _run(sender)
    assert len(sender.sent) == 1
    assert lead["id"] in result["check_delivery"]
    assert store.get_lead(lead["id"])["status"] == "check_delivery"
    sender2 = MimeSender()
    _run(sender2, now=DUE_NOW + timedelta(hours=1))
    assert sender2.sent == []


# ---- 10 Dockerfile comment

def test_dockerfile_comment_describes_the_new_scheduler_jobs():
    text = open("Dockerfile", encoding="utf-8").read()
    assert "daily send batch" not in text
    assert "outreach" in text.lower() and "follow-up" in text.lower()


# ---- in-app follow-up job (final review item 3): the default laptop deploy
# runs no scheduler container, so the web process runs the follow-ups too.

class _FakeClock:
    """now() and an async sleep that moves it forward."""

    def __init__(self, start):
        self.t = start
        self.sleeps = []

    def now(self):
        return self.t

    async def sleep(self, s):
        self.sleeps.append(s)
        self.t = self.t + timedelta(seconds=s)


def test_next_followup_run_times():
    nxt = sequence.next_followup_run
    tue = lambda h, m=0: datetime(2026, 11, 17, h, m, tzinfo=sequence.IST)  # noqa: E731
    assert nxt(tue(9)) == tue(10, 30)
    assert nxt(tue(10, 30)) == tue(15, 30)        # strictly after
    assert nxt(tue(16)) == datetime(2026, 11, 18, 10, 30, tzinfo=sequence.IST)
    fri_evening = datetime(2026, 11, 20, 16, 0, tzinfo=sequence.IST)
    assert nxt(fri_evening) == datetime(2026, 11, 23, 10, 30, tzinfo=sequence.IST)   # Monday
    assert sequence.FOLLOWUP_RUN_TIMES_IST == ((10, 30), (15, 30))
    import scheduler
    assert scheduler.FOLLOWUP_RUN_TIMES_IST is sequence.FOLLOWUP_RUN_TIMES_IST


async def test_in_app_followup_job_runs_at_1030_and_1530_weekdays(monkeypatch):
    import asyncio
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUPS_IN_APP", True, raising=False)
    clock = _FakeClock(datetime(2026, 11, 19, 8, 0, tzinfo=sequence.IST))   # Thursday
    runs = []

    def run():
        runs.append(clock.now())
        if len(runs) == 3:
            raise asyncio.CancelledError
        return {"skipped": None}

    with pytest.raises(asyncio.CancelledError):
        await app_module._followup_job(run=run, now=clock.now, sleep=clock.sleep)
    assert runs == [datetime(2026, 11, 19, 10, 30, tzinfo=sequence.IST),
                    datetime(2026, 11, 19, 15, 30, tzinfo=sequence.IST),
                    datetime(2026, 11, 20, 10, 30, tzinfo=sequence.IST)]
    assert max(clock.sleeps) <= 300   # sleeps in slices, so a laptop wake up is noticed


async def test_in_app_followup_job_retries_busy_runs_until_18(monkeypatch):
    import asyncio
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUPS_IN_APP", True, raising=False)
    clock = _FakeClock(datetime(2026, 11, 19, 15, 0, tzinfo=sequence.IST))
    runs = []

    def run():
        runs.append(clock.now())
        if clock.now() >= datetime(2026, 11, 20, 10, 30, tzinfo=sequence.IST):
            raise asyncio.CancelledError
        return {"skipped": "busy"}

    with pytest.raises(asyncio.CancelledError):
        await app_module._followup_job(run=run, now=clock.now, sleep=clock.sleep)
    times = [t.strftime("%d %H:%M") for t in runs]
    assert times[0] == "19 15:30" and times[1] == "19 15:45"
    assert "19 18:00" in times and "19 18:15" not in times
    assert times[-1] == "20 10:30"


async def test_in_app_followup_job_off_or_never_raises(monkeypatch):
    import asyncio
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUPS_IN_APP", False, raising=False)

    async def no_sleep(_s):
        raise AssertionError("must not wait when disabled")

    await app_module._followup_job(run=lambda: 1 / 0, sleep=no_sleep)
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUPS_IN_APP", True, raising=False)
    clock = _FakeClock(datetime(2026, 11, 19, 10, 0, tzinfo=sequence.IST))
    calls = []

    def run():
        calls.append(1)
        if len(calls) == 2:
            raise asyncio.CancelledError
        raise RuntimeError("imap down")

    with pytest.raises(asyncio.CancelledError):
        await app_module._followup_job(run=run, now=clock.now, sleep=clock.sleep)
    assert len(calls) == 2


def test_followups_in_app_defaults_on_and_lifespan_starts_it():
    # conftest turns it off for tests; the shipped default is on
    assert 'os.getenv("OUTREACH_FOLLOWUPS_IN_APP", "true")' in inspect.getsource(config)
    src = inspect.getsource(app_module._lifespan)
    assert "_followup_job()" in src


async def test_in_app_followup_job_respects_the_lease(env, monkeypatch):
    """A scheduler container (or a day 1 batch) holding the outreach lease:
    the in-app run sends nothing and retries in 15 minutes."""
    import asyncio
    lead = await _sent_1()
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("INSERT INTO outreach_batches (geography, lead_ids_json, status, heartbeat_at) "
                 "VALUES ('followup', '[]', 'running', ?)", (runner._stamp(),))
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUPS_IN_APP", True, raising=False)
    clock = _FakeClock(datetime(2026, 11, 19, 10, 0, tzinfo=sequence.IST))
    sender = MimeSender()
    results = []

    def run():
        results.append(_run(sender, now=clock.now()))
        if len(results) == 2:
            raise asyncio.CancelledError
        return results[-1]

    with pytest.raises(asyncio.CancelledError):
        await app_module._followup_job(run=run, now=clock.now, sleep=clock.sleep)
    assert [r["skipped"] for r in results] == ["busy", "busy"]
    assert clock.now() == datetime(2026, 11, 19, 10, 45, tzinfo=sequence.IST)
    assert sender.sent == [] and store.get_lead(lead["id"])["status"] == "sent_1"


def test_default_followup_run_uses_the_shared_function_with_the_app_sender(monkeypatch):
    seen = {}
    monkeypatch.setattr(sequence, "run_due_followups", lambda **k: seen.update(k) or {"skipped": None})
    assert app_module._run_followups_in_app() == {"skipped": None}
    assert seen["sender"] is app_module.ses


def test_docker_compose_comment_mentions_the_in_app_followups():
    from pathlib import Path
    text = (Path(__file__).parent / "docker-compose.yml").read_text(encoding="utf-8")
    assert "OUTREACH_FOLLOWUPS_IN_APP" in text and "lease" in text.lower()


async def test_in_app_followup_run_shows_as_running(monkeypatch):
    """The in-app job sets the flag the follow-ups route reports, so the
    Outreach button shows a run in progress (and a click answers 409)."""
    import asyncio
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUPS_IN_APP", True, raising=False)
    sequence._reset_for_tests()
    clock = _FakeClock(datetime(2026, 11, 19, 10, 0, tzinfo=sequence.IST))
    seen = []

    def run():
        seen.append(sequence._route_running)
        if len(seen) == 2:
            raise asyncio.CancelledError
        return {"skipped": None}

    with pytest.raises(asyncio.CancelledError):
        await app_module._followup_job(run=run, now=clock.now, sleep=clock.sleep)
    assert seen == [True, True]
    assert sequence._route_running is False

    # a run the route already started keeps its flag
    sequence._route_running = True
    clock2 = _FakeClock(datetime(2026, 11, 19, 10, 0, tzinfo=sequence.IST))

    def run_once():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await app_module._followup_job(run=run_once, now=clock2.now, sleep=clock2.sleep)
    assert sequence._route_running is True
    sequence._reset_for_tests()
