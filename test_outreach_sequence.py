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
DAY_10 = datetime(2026, 11, 25, 5, 0, tzinfo=timezone.utc)         # Wed, day 10
DAY_9 = datetime(2026, 11, 24, 5, 0, tzinfo=timezone.utc)          # Tue, day 9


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
                 ((_today() - timedelta(days=20)).isoformat(), lead["id"]))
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


async def test_more_than_9_days_after_touch1_marks_inactive_without_sending(env):
    lead = await _sent_1()
    sender = MimeSender()
    result = _run(sender, now=DAY_10)
    assert sender.sent == [] and lead["id"] in result["inactive"]
    after = store.get_lead(lead["id"])
    assert after["status"] == "inactive" and after["inactive_reason"]
    assert after["touch2_sent_at"] is None


async def test_day_9_still_sends(env):
    lead = await _sent_1()
    sender = MimeSender()
    assert _run(sender, now=DAY_9)["sent"] == [lead["id"]]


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
    assert after["status"] == "failed" and "follow-up" in after["last_error"].lower()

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
    assert 'minute=30' in start[start.index("_safe_outreach_followups"):] or "minute=30" in start
    import main
    assert callable(main.run_batch) and callable(main.run_followups)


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
