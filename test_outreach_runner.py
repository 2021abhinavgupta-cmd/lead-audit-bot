"""Day 1 batch sender (Task 8): one geography per batch, paced 60 to 240 s,
every gate re-checked right before each send, the lead claimed (queued ->
sending_1) before the transport is called.

No network: the sender is a real BaseSender whose transport only records
(RecordingSender), so send_guard.check inside BaseSender still runs. Sleeps
are a recording fake.
"""
import asyncio
import sqlite3
import time as _time
from datetime import date, datetime, timedelta, timezone

import pytest

import app as app_module
from emailer import send_guard
from emailer.base_sender import BaseSender
from emailer.smtp_sender import DeliveryUnknownError
from import_test_support import client_with_key, make_outreach_ready, use_temp_db
from outreach import audits, runner, service, store
from reporting import report as reporting_report
from storage import db

FROM = "kshitij@outreach-mmga.example"
FAKE_PDF = b"%PDF-1.4 fake"


def _today() -> date:
    return datetime.now(audits.IST).date()


class RecordingSender(BaseSender):
    """A real BaseSender (guard, suppression, message build, retry) whose
    transport records instead of connecting anywhere."""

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
        self.sent.append({"to": to_email, "subject": str(msg["Subject"]), "message_id": str(msg["Message-ID"]),
                          "from": str(msg["From"])})

    def check_quota(self):
        return {"Max24HourSend": 50.0, "SentLast24Hours": 0.0, "Remaining": 50.0}


class FakeSleep:
    def __init__(self, hook=None):
        self.delays = []
        self.hook = hook

    async def __call__(self, delay):
        self.delays.append(delay)
        if self.hook:
            self.hook(len(self.delays))


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "PDF_DIR", str(tmp_path / "outreach_pdfs"))
    monkeypatch.setattr(audits, "SHOTS_DIR", str(tmp_path / "outreach_shots"))
    make_outreach_ready(monkeypatch, FROM)

    async def fake_render(html, margin_mm=0):
        return FAKE_PDF

    monkeypatch.setattr(reporting_report, "render_pdf", fake_render)
    monkeypatch.setattr("emailer.base_sender.time.sleep", lambda s: None)
    runner._reset_for_tests()
    yield tmp_path
    runner._reset_for_tests()


@pytest.fixture
def unpaused(env):
    db.set_setting("sending_paused", "0")


NAMES = [("Glow Co", "glowco"), ("Bloom Botanics", "bloombotanics"), ("Fern Studio", "fernstudio"),
         ("Kiwi Kitchen", "kiwikitchen"), ("Juniper Home", "juniperhome")]


def _snapshot(handle):
    return {"platform": "instagram",
            "profile": {"platform": "instagram", "handle": handle, "analyzed": True, "activity_known": True,
                        "followers": 12000, "following": 300, "posts_count": 480, "posts_last_30_days": 9},
            "issues": [{"severity": "medium", "label": "Thin or empty bio", "detail": "The bio has one line."}]}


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


async def _queued(n: int, geography="india", start=0) -> list[int]:
    today = _today()
    ids = []
    for k in range(start, start + n):
        company, handle = NAMES[k]
        lead = service.create_from_payload({
            "company": company, "contact_name": "Asha Rao", "email": f"founder@{handle}.in",
            "instagram_handle": handle, "website": f"{handle}.in", "industry": "d2c_ecommerce",
            "geography": geography, "revenue_band": "under_5cr", "sells_d2c": True, "brand_visible": True,
            "source": "social", "auto_snapshot": _snapshot(handle)})
        clean, problems = audits.validate_manual_audit(_audit(today), lead=lead)
        assert not problems, problems
        audits.save_manual_audit(lead["id"], clean, auditor="Claude")
        queued = await service.queue(lead["id"], today)
        assert queued["status"] == "queued"
        ids.append(lead["id"])
    return ids


def _history() -> list[dict]:
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM email_history ORDER BY id")]
    finally:
        conn.close()


def _batch(batch_id) -> dict:
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM outreach_batches WHERE id = ?", (batch_id,)).fetchone())
    finally:
        conn.close()


async def _run(ids, sender, sleep=None, rng=None):
    sleep = sleep or FakeSleep()
    kwargs = {"sender": sender, "sleep": sleep}
    if rng:
        kwargs["rng"] = rng
    started = await runner.start_batch(ids, **kwargs)
    assert started["started"] is True
    await runner._task
    return started, sleep


# ---------------------------------------------------------------- refusals

async def test_mixed_geography_batch_refused_before_anything_is_sent(env):
    india = await _queued(1, "india")
    uae = await _queued(1, "uae", start=1)
    sender = RecordingSender()
    with pytest.raises(service.FlowError) as raised:
        await runner.start_batch(india + uae, sender=sender, sleep=FakeSleep())
    assert raised.value.status_code == 409 and raised.value.detail["code"] == "mixed_geography"
    assert sender.sent == [] and _history() == []
    assert all(store.get_lead(i)["status"] == "queued" for i in india + uae)
    assert runner.progress()["running"] is False


async def test_not_queued_leads_are_refused_with_their_ids(env):
    ids = await _queued(2)
    service.unqueue(ids[1])
    with pytest.raises(service.FlowError) as raised:
        await runner.start_batch(ids + [9999], sender=RecordingSender(), sleep=FakeSleep())
    assert raised.value.status_code == 409
    assert raised.value.detail["code"] == "not_queued" and raised.value.detail["ids"] == [ids[1], 9999]


async def test_an_archived_queued_lead_is_refused_at_batch_start(env):
    ids = await _queued(1)
    store.archive(ids[0], "other_off_target")  # archive without unqueueing (any status can be archived)
    with pytest.raises(service.FlowError) as raised:
        await runner.start_batch(ids, sender=RecordingSender(), sleep=FakeSleep())
    assert raised.value.detail["code"] == "not_queued"


@pytest.mark.real_send_guard
async def test_batch_larger_than_weekly_remaining_refused(env, unpaused):
    for k in range(28):
        db.log_email("Other", "", f"someone{k}@elsewhere.example", FROM, "s", "b", variant="outreach-d1-india")
    ids = await _queued(3)
    with pytest.raises(service.FlowError) as raised:
        await runner.start_batch(ids, sender=RecordingSender(), sleep=FakeSleep())
    assert raised.value.status_code == 429
    assert raised.value.detail["code"] == "weekly_cap" and raised.value.detail["remaining"] == 2
    assert all(store.get_lead(i)["status"] == "queued" for i in ids)


@pytest.mark.real_send_guard
async def test_batch_larger_than_daily_remaining_refused(env, unpaused, monkeypatch):
    monkeypatch.setattr(runner.config, "DAILY_EMAIL_LIMIT", 2)
    ids = await _queued(3)
    with pytest.raises(service.FlowError) as raised:
        await runner.start_batch(ids, sender=RecordingSender(), sleep=FakeSleep())
    assert raised.value.status_code == 429
    assert raised.value.detail["code"] == "daily_cap" and raised.value.detail["remaining"] == 2


@pytest.mark.real_send_guard
async def test_a_paused_app_refuses_the_batch_with_423(env):
    ids = await _queued(1)  # the app_settings row is missing: paused
    with pytest.raises(service.FlowError) as raised:
        await runner.start_batch(ids, sender=RecordingSender(), sleep=FakeSleep())
    assert raised.value.status_code == 423 and raised.value.detail["code"] == "sending_paused"


async def test_only_one_batch_at_a_time(env):
    ids = await _queued(3)
    gate = asyncio.Event()

    async def blocking_sleep(delay):
        await gate.wait()

    sender = RecordingSender()
    started = await runner.start_batch(ids[:2], sender=sender, sleep=blocking_sleep)
    assert started["started"]
    for _ in range(50):
        if sender.sent:
            break
        await asyncio.sleep(0.01)
    with pytest.raises(service.FlowError) as raised:
        await runner.start_batch(ids[2:], sender=sender, sleep=FakeSleep())
    assert raised.value.status_code == 409 and raised.value.detail["code"] == "batch_running"
    gate.set()
    await runner._task
    assert len(sender.sent) == 2
    assert store.get_lead(ids[2])["status"] == "queued"


# ---------------------------------------------------------------- sending

async def test_sends_in_order_with_jittered_gaps_between_not_after_last(env):
    ids = await _queued(4)
    calls = []

    def rng(a, b):
        calls.append((a, b))
        return a + (b - a) * 0.5

    sender = RecordingSender()
    started, sleep = await _run(ids, sender, rng=rng)
    assert [s["to"] for s in sender.sent] == [store.get_lead(i)["email"] for i in ids]
    assert len(sleep.delays) == len(ids) - 1
    assert calls == [(60, 240)] * (len(ids) - 1)
    assert all(60 <= d <= 240 for d in sleep.delays)
    batch = _batch(started["batch_id"])
    assert batch["status"] == "done" and batch["sent_count"] == 4 and batch["geography"] == "india"
    prog = runner.progress()
    assert prog["running"] is False and prog["sent"] == 4 and prog["pending"] == 0


async def test_default_gaps_are_random_within_60_and_240(env):
    ids = await _queued(3)
    _, sleep = await _run(ids, RecordingSender())
    assert len(sleep.delays) == 2 and all(60 <= d <= 240 for d in sleep.delays)


async def test_success_logs_history_and_sets_touch2_due_day4_10am_ist(env, monkeypatch):
    ids = await _queued(1)
    sent_at = datetime(2026, 11, 18, 5, 0, tzinfo=timezone.utc)  # Wednesday 10:30 IST
    monkeypatch.setattr(runner, "_now", lambda: sent_at)
    monkeypatch.setattr(runner, "_today", _today)
    sender = RecordingSender()
    started, _ = await _run(ids, sender)
    lead = store.get_lead(ids[0])
    [row] = _history()
    assert lead["status"] == "sent_1"
    assert lead["touch1_sent_at"] == "2026-11-18 05:00:00"
    assert lead["touch2_due_at"] == "2026-11-21 04:30:00"
    assert lead["touch1_message_id"] == sender.sent[0]["message_id"] == row["message_id"]
    assert lead["touch1_history_id"] == row["id"] and lead["batch_id"] == started["batch_id"]
    assert row["variant"] == "outreach-d1-india" and row["sender_email"] == FROM
    assert row["target_email"] == lead["email"] and row["subject"] == lead["subject_1"]
    assert row["body"] == lead["body_1"] and not row["delivery_status"]
    assert lead["last_error"] is None


def test_touch2_due_is_10am_ist_on_day_4():
    assert runner.touch2_due_at(datetime(2026, 11, 18, 5, 0, tzinfo=timezone.utc)) == "2026-11-21 04:30:00"
    # 23:00 UTC is already the next day in India: day 1 is the IST date.
    assert runner.touch2_due_at(datetime(2026, 11, 18, 23, 0, tzinfo=timezone.utc)) == "2026-11-22 04:30:00"


async def test_the_international_variant_is_logged_for_uae(env):
    ids = await _queued(1, "uae")
    await _run(ids, RecordingSender())
    assert _history()[0]["variant"] == "outreach-d1-intl"


async def test_each_send_rechecks_gates(env):
    ids = await _queued(3)
    emails = [store.get_lead(i)["email"] for i in ids]

    def hook(n):
        if n == 1:
            db.add_suppression(emails[1], "unsubscribe")
            db.log_reply("<r1@x>", "", emails[2], emails[2], "Re: hi")

    sender = RecordingSender()
    await _run(ids, sender, sleep=FakeSleep(hook))
    assert [s["to"] for s in sender.sent] == [emails[0]]
    assert store.get_lead(ids[1])["status"] == "unsubscribed"
    replied = store.get_lead(ids[2])
    assert replied["status"] == "replied_manual" and replied["replied_at"]
    prog = runner.progress()
    assert prog["sent"] == 1 and prog["skipped"] == 2


@pytest.mark.real_send_guard
async def test_pause_flipped_mid_batch_stops_the_batch_and_leaves_the_rest_queued(env, unpaused):
    ids = await _queued(3)

    def hook(n):
        db.set_setting("sending_paused", "1")

    sender = RecordingSender()
    started, _ = await _run(ids, sender, sleep=FakeSleep(hook))
    assert len(sender.sent) == 1
    assert [store.get_lead(i)["status"] for i in ids] == ["sent_1", "queued", "queued"]
    prog = runner.progress()
    assert prog["stopped"] == "sending_paused"
    assert _batch(started["batch_id"])["status"] == "stopped"


@pytest.mark.parametrize("change", ["archived", "audit_too_old", "already_emailed", "duplicate",
                                    "copy_broken", "pdf_missing"])
async def test_a_lead_that_fails_a_gate_at_send_time_is_not_sent(env, monkeypatch, change):
    ids = await _queued(1)
    lead = store.get_lead(ids[0])
    if change == "archived":
        store.archive(ids[0], "other_off_target")
    elif change == "audit_too_old":
        monkeypatch.setattr(runner, "_today", lambda: _today() + timedelta(days=30))
    elif change == "already_emailed":
        db.log_email("Other", "", lead["email"].upper(), FROM, "s", "b")
    elif change == "duplicate":
        store.create_lead({"company": "Copy", "email": lead["email"], "instagram_handle": "othercopy",
                           "geography": "india"})
    elif change == "copy_broken":
        store.update_lead(ids[0], body_1=lead["body_1"] + " We guarantee results - promise.")
    elif change == "pdf_missing":
        import os
        os.remove(lead["pdf_path"])
    sender = RecordingSender()
    outcome = runner._send_one(ids[0], 1, sender)
    assert outcome.startswith("skipped:"), outcome
    assert sender.sent == [] and _history() == ([] if change != "already_emailed" else _history())
    assert store.get_lead(ids[0])["status"] == "queued"
    if change != "archived":
        assert store.get_lead(ids[0])["last_error"]


async def test_copy_problems_are_checked_on_the_stored_text(env):
    ids = await _queued(1)
    lead = store.get_lead(ids[0])
    store.update_lead(ids[0], subject_1=lead["subject_1"] + " 3x")
    assert runner._send_one(ids[0], 1, RecordingSender()) == "skipped:blocked"


async def test_claim_before_send_prevents_double_send(env):
    ids = await _queued(1)
    inner = []

    def again(to_email):
        # a second worker reaching the same lead while the first is mid send
        inner.append(runner._send_one(ids[0], 1, RecordingSender()))

    sender = RecordingSender(on_send=again)
    assert runner._send_one(ids[0], 1, sender) == "sent"
    assert inner == ["skipped:not_queued"]
    assert runner._send_one(ids[0], 1, sender) == "skipped:not_queued"
    assert len(sender.sent) == 1 and len(_history()) == 1


async def test_a_guard_refusal_inside_the_sender_puts_the_lead_back_to_queued(env, monkeypatch):
    ids = await _queued(2)
    calls = {"n": 0}

    def check(*a, **k):
        calls["n"] += 1
        if calls["n"] >= 2:  # our own pre check passes, BaseSender's check refuses
            raise send_guard.SendRefused("weekly_cap", "cap", 429, extra={"remaining": 0})

    monkeypatch.setattr(send_guard, "check", check)
    sender = RecordingSender()
    await _run(ids, sender)
    assert sender.sent == []
    assert [store.get_lead(i)["status"] for i in ids] == ["queued", "queued"]
    assert runner.progress()["stopped"] == "weekly_cap"


async def test_transport_error_marks_failed_with_message(env):
    ids = await _queued(1)
    sender = RecordingSender(fail=Exception("SMTP error 554: rejected by policy"))
    await _run(ids, sender)
    lead = store.get_lead(ids[0])
    assert lead["status"] == "failed" and "554: rejected by policy" in lead["last_error"]
    assert _history() == []
    assert runner.progress()["failed"] == 1


async def test_repeated_transport_failures_stop_the_batch(env):
    ids = await _queued(3)
    sender = RecordingSender(fail=Exception("SMTP error 535: bad login"))
    await _run(ids, sender)
    assert [store.get_lead(i)["status"] for i in ids] == ["failed", "failed", "queued"]
    assert runner.progress()["stopped"] == "repeated_failures"


async def test_delivery_unknown_is_logged_flagged_and_never_retried(env):
    ids = await _queued(2)
    sender = RecordingSender(fail=DeliveryUnknownError("Delivery unknown: the connection dropped"))
    await _run(ids, sender)
    lead = store.get_lead(ids[0])
    [row] = _history()
    assert row["delivery_status"] == "unknown" and row["variant"] == "outreach-d1-india"
    assert row["target_email"] == lead["email"] and row["sender_email"] == FROM
    assert row["message_id"], "the Message-ID handed to the transport is kept for reply matching"
    assert lead["status"] == "check_delivery" and "Delivery unknown" in lead["last_error"]
    assert lead["touch1_history_id"] == row["id"] and lead["touch1_message_id"] == row["message_id"]
    assert lead["touch2_due_at"] is None
    assert store.get_lead(ids[1])["status"] == "queued", "the batch stops after a delivery unknown"
    prog = runner.progress()
    assert prog["stopped"] == "delivery_unknown" and prog["check_delivery"] == [ids[0]]
    with pytest.raises(service.FlowError) as raised:
        await runner.retry_failed(ids[0], _today())
    assert raised.value.detail["code"] == "not_failed"


async def test_a_false_from_the_sender_means_suppressed_and_nothing_sent(env, monkeypatch):
    ids = await _queued(1)
    email = store.get_lead(ids[0])["email"]
    real = db.is_suppressed
    armed = {"on": False}

    def late(address):
        # not suppressed at the runner's checks, suppressed at BaseSender's
        # last moment check (which comes after the guard check)
        if armed["on"] and address.strip().lower() == email:
            return True
        return real(address)

    monkeypatch.setattr(db, "is_suppressed", late)
    monkeypatch.setattr(send_guard, "check", lambda *a, **k: armed.update(on=True))
    sender = RecordingSender()
    assert runner._send_one(ids[0], 1, sender) == "skipped:suppressed"
    assert sender.sent == [] and store.get_lead(ids[0])["status"] == "unsubscribed"


async def test_a_history_write_failure_after_a_send_needs_a_manual_check(env, monkeypatch):
    ids = await _queued(1)

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "log_email", broken)
    sender = RecordingSender()
    assert runner._send_one(ids[0], 1, sender) == "stopped:history_failed"
    lead = store.get_lead(ids[0])
    assert len(sender.sent) == 1
    assert lead["status"] == "check_delivery" and sender.sent[0]["message_id"] in lead["last_error"]
    assert lead["touch1_message_id"] == sender.sent[0]["message_id"]


async def test_cancel_during_the_gap_stops_before_the_next_send(env):
    ids = await _queued(3)

    async def sleep(delay):
        runner.cancel()
        await asyncio.sleep(3600)  # cancel() wakes the runner from its gap

    sender = RecordingSender()
    started = await runner.start_batch(ids, sender=sender, sleep=sleep)
    await asyncio.wait_for(asyncio.shield(runner._task), timeout=5)
    assert len(sender.sent) == 1
    assert [store.get_lead(i)["status"] for i in ids] == ["sent_1", "queued", "queued"]
    assert _batch(started["batch_id"])["status"] == "cancelled"
    assert runner.progress()["running"] is False


async def test_progress_reports_the_running_batch(env):
    ids = await _queued(2)
    seen = {}
    gate = asyncio.Event()

    async def sleep(delay):
        seen.update(runner.progress())
        gate.set()

    await _run(ids, RecordingSender(), sleep=sleep)
    assert seen["running"] is True and seen["geography"] == "india"
    assert seen["sent"] == 1 and seen["pending"] == 1 and seen["next_send_at"]
    for key in ("batch_id", "failed", "current"):
        assert key in seen


# ---------------------------------------------------------------- interrupted and retry

def _force_status(lead_id, **fields):
    conn = sqlite3.connect(db.DB_PATH)
    try:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE outreach_leads SET {sets} WHERE id = ?", [*fields.values(), lead_id])
        conn.commit()
    finally:
        conn.close()


async def test_reset_interrupted_marks_sending_leads_failed(env):
    ids = await _queued(3)
    _force_status(ids[0], status="sending_1")
    _force_status(ids[1], status="sending_1")
    db.log_email("Bloom Botanics", "", store.get_lead(ids[1])["email"], FROM, "s", "b",
                 variant="outreach-d1-india")
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("INSERT INTO outreach_batches (geography, lead_ids_json, status) VALUES ('india', '[]', 'running')")
    conn.commit()
    conn.close()
    assert runner.reset_interrupted() == 2
    first, second = store.get_lead(ids[0]), store.get_lead(ids[1])
    assert first["status"] == "failed"
    assert first["last_error"] == "Interrupted while sending. Check History before retrying."
    # History shows a send to this address: it may have gone out, never re-queue it
    assert second["status"] == "check_delivery"
    assert store.get_lead(ids[2])["status"] == "queued"
    assert _batch(1)["status"] == "interrupted"


async def test_retry_a_failed_lead_reruns_every_check_and_requeues_it(env):
    ids = await _queued(1)
    await _run(ids, RecordingSender(fail=Exception("SMTP error 550: mailbox unavailable")))
    assert store.get_lead(ids[0])["status"] == "failed"
    lead = await runner.retry_failed(ids[0], _today())
    assert lead["status"] == "queued" and lead["subject_1"] and lead["body_1"]
    sender = RecordingSender()
    runner._reset_for_tests()
    await _run(ids, sender)
    assert len(sender.sent) == 1 and store.get_lead(ids[0])["status"] == "sent_1"


async def test_retry_is_refused_when_a_check_fails(env):
    ids = await _queued(1)
    await _run(ids, RecordingSender(fail=Exception("SMTP error 550")))
    db.add_suppression(store.get_lead(ids[0])["email"])
    with pytest.raises(service.FlowError) as raised:
        await runner.retry_failed(ids[0], _today())
    assert raised.value.status_code == 409
    assert store.get_lead(ids[0])["status"] == "failed"


async def test_retry_of_an_interrupted_lead_needs_confirmation(env):
    ids = await _queued(1)
    _force_status(ids[0], status="sending_1")
    runner.reset_interrupted()
    with pytest.raises(service.FlowError) as raised:
        await runner.retry_failed(ids[0], _today())
    assert raised.value.detail["code"] == "confirm_not_sent"
    lead = await runner.retry_failed(ids[0], _today(), confirm_not_sent=True)
    assert lead["status"] == "queued"


async def test_retry_never_requeues_a_lead_with_a_send_on_record(env):
    ids = await _queued(1)
    await _run(ids, RecordingSender(fail=Exception("SMTP error 550")))
    db.log_email("Glow Co", "", store.get_lead(ids[0])["email"], FROM, "s", "b")
    with pytest.raises(service.FlowError) as raised:
        await runner.retry_failed(ids[0], _today(), confirm_not_sent=True)
    assert raised.value.status_code == 409
    assert store.get_lead(ids[0])["status"] == "failed"


# ---------------------------------------------------------------- db helpers

def test_log_email_returns_the_new_row_id(env):
    first = db.log_email("A", "", "a@x.example", FROM, "s", "b")
    second = db.log_email("B", "", "b@x.example", FROM, "s", "b", delivery_status="unknown")
    assert isinstance(first, int) and second == first + 1
    assert _history()[1]["delivery_status"] == "unknown"


def test_v21_adds_delivery_status_and_is_rerunnable(env):
    conn = sqlite3.connect(db.DB_PATH)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(email_history)")}
        assert "delivery_status" in cols
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 21
        conn.execute("PRAGMA user_version = 20")
        conn.commit()
    finally:
        conn.close()
    db.init_db()  # the column already exists: skipped, not an error
    conn = sqlite3.connect(db.DB_PATH)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 21
    finally:
        conn.close()


# ---------------------------------------------------------------- routes

def _client(monkeypatch, sender):
    monkeypatch.setattr(app_module, "ses", sender)
    return client_with_key(monkeypatch)


async def test_batch_routes_refuse_mixed_geography_and_report_progress(env, monkeypatch):
    india = await _queued(1, "india")
    uae = await _queued(1, "uae", start=1)
    client = _client(monkeypatch, RecordingSender())
    r = client.post("/api/outreach/batches", json={"lead_ids": india + uae})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mixed_geography"
    r = client.get("/api/outreach/batches/progress")
    assert r.status_code == 200
    assert {"running", "batch_id", "geography", "sent", "failed", "pending", "current",
            "next_send_at"} <= set(r.json())
    r = client.post("/api/outreach/batches/cancel")
    assert r.status_code == 200 and r.json()["running"] is False
    assert client.post("/api/outreach/batches", json={"lead_ids": []}).status_code == 422


async def test_batch_route_sends_through_the_app_sender(env, monkeypatch):
    ids = await _queued(1)
    sender = RecordingSender()
    client = _client(monkeypatch, sender)
    with client:
        r = client.post("/api/outreach/batches", json={"lead_ids": ids})
        assert r.status_code == 200, r.text
        assert r.json()["started"] is True
        for _ in range(200):
            if not client.get("/api/outreach/batches/progress").json()["running"]:
                break
            _time.sleep(0.02)
    assert len(sender.sent) == 1 and store.get_lead(ids[0])["status"] == "sent_1"


async def test_retry_route(env, monkeypatch):
    ids = await _queued(1)
    _force_status(ids[0], status="failed", last_error="SMTP error 550")
    client = _client(monkeypatch, RecordingSender())
    r = client.post(f"/api/outreach/leads/{ids[0]}/retry", json={})
    assert r.status_code == 200, r.text
    assert r.json()["lead"]["status"] == "queued"
    r = client.post(f"/api/outreach/leads/{ids[0]}/retry", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_failed"


async def test_startup_resets_interrupted_sends(env, monkeypatch):
    ids = await _queued(1)
    _force_status(ids[0], status="sending_1")
    client = _client(monkeypatch, RecordingSender())
    with client:
        pass
    assert store.get_lead(ids[0])["status"] == "failed"


@pytest.mark.parametrize("method,path", [("post", "/api/outreach/batches"),
                                         ("get", "/api/outreach/batches/progress"),
                                         ("post", "/api/outreach/batches/cancel"),
                                         ("post", "/api/outreach/leads/1/retry")])
def test_batch_routes_require_api_key(env, monkeypatch, method, path):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_module.config, "API_KEY", "secret-key")
    client = TestClient(app_module.app, raise_server_exceptions=False)
    kwargs = {"json": {"lead_ids": [1]}} if method == "post" else {}
    assert getattr(client, method)(path, **kwargs).status_code in (401, 403)


def test_batch_route_is_registered_above_the_static_mount():
    paths = [getattr(r, "path", "") for r in app_module.app.routes]
    # the frontend mount exists only when frontend/dist was built
    mount = next((i for i, r in enumerate(app_module.app.routes) if getattr(r, "path", None) == ""),
                 len(paths))
    for p in ("/api/outreach/batches", "/api/outreach/batches/progress", "/api/outreach/batches/cancel"):
        assert paths.index(p) < mount
