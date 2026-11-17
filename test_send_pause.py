"""Global sending pause (Task 1 of the outreach rework).

Every test here opts back in to the real guard with @pytest.mark.real_send_guard
(conftest.py makes it a no op for every other test) and uses a fresh database in
tmp_path, which has no `sending_paused` row and so is paused.
"""
import asyncio
import re
from pathlib import Path

import pytest

import app as app_module
import config
from emailer import send_guard
from emailer.base_sender import BaseSender
from emailer.send_guard import SendRefused
from storage import db
from import_test_support import client_with_key, seed_lead, use_temp_db

pytestmark = pytest.mark.real_send_guard

ROOT = Path(__file__).parent


class _RecordingSender(BaseSender):
    """A real BaseSender whose transport only records what reached it."""
    provider_name = "recording"

    def __init__(self, from_email="k@outreach-example.com"):
        super().__init__(from_email=from_email)
        self.transport_calls = []

    def _transport_send(self, msg, to_email):
        self.transport_calls.append(to_email)

    def check_quota(self):
        return {"Max24HourSend": 100, "SentLast24Hours": 0, "Remaining": 100}


@pytest.fixture
def fresh_db(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "MAIN_SENDING_DOMAINS", ["mmga.agency"], raising=False)
    monkeypatch.setattr(config, "OUTREACH_REQUIRED", True, raising=False)
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "", raising=False)
    return tmp_path


# ---- send_guard ------------------------------------------------------------

def test_missing_setting_means_paused(fresh_db):
    assert db.get_setting("sending_paused") is None
    assert send_guard.is_paused() is True


def test_a_settings_read_error_means_paused(fresh_db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(db, "get_setting", boom)
    assert send_guard.is_paused() is True


def test_check_refuses_while_paused(fresh_db):
    with pytest.raises(SendRefused) as exc:
        send_guard.check("k@outreach-example.com", "x@y.com")
    assert exc.value.code == "sending_paused"
    assert exc.value.http_status == 423
    assert exc.value.to_detail()["code"] == "sending_paused"
    assert exc.value.to_detail()["message"]


def test_main_domain_sender_refused_even_when_unpaused(fresh_db):
    db.set_setting("sending_paused", "0")
    for sender in ("k@mmga.agency", "k@mail.mmga.agency", "K@MMGA.AGENCY"):
        with pytest.raises(SendRefused) as exc:
            send_guard.check(sender, "x@y.com")
        assert exc.value.code == "main_domain_sender"
        assert exc.value.http_status == 409


def test_a_lookalike_domain_is_not_a_main_domain():
    assert send_guard.is_main_domain("mmga.agency") is True
    assert send_guard.is_main_domain("mail.mmga.agency") is True
    assert send_guard.is_main_domain("notmmga.agency") is False
    assert send_guard.is_main_domain("") is False


def test_domain_of_handles_display_names_and_case():
    assert send_guard.domain_of("Kshitij <K@Outreach-Example.com>") == "outreach-example.com"
    assert send_guard.domain_of("no-at-sign") == ""
    assert send_guard.domain_of(None) == ""


def test_sender_off_the_outreach_domain_refused_when_unpaused(fresh_db, monkeypatch):
    db.set_setting("sending_paused", "0")
    with pytest.raises(SendRefused) as exc:
        send_guard.check("k@other.com", "x@y.com")
    assert exc.value.code == "outreach_sender_missing"
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "k@outreach-example.com")
    with pytest.raises(SendRefused) as exc:
        send_guard.check("k@other.com", "x@y.com")
    assert exc.value.code == "outreach_sender_missing"
    send_guard.check("k@outreach-example.com", "x@y.com")   # the configured sender passes


def test_unpause_refused_without_outreach_sender(fresh_db):
    with pytest.raises(SendRefused) as exc:
        send_guard.set_paused(False)
    assert exc.value.code == "outreach_not_ready"
    assert exc.value.http_status == 409
    assert exc.value.problems
    assert exc.value.to_detail()["problems"] == exc.value.problems
    assert send_guard.is_paused() is True
    assert db.get_setting("sending_paused") != "0"


def test_unpause_refused_for_main_domain_outreach_address(fresh_db, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "k@mmga.agency")
    with pytest.raises(SendRefused) as exc:
        send_guard.set_paused(False)
    assert exc.value.code == "outreach_not_ready"
    assert any("main domain" in p for p in exc.value.problems)
    assert send_guard.is_paused() is True


def test_unpause_allowed_with_a_separate_outreach_address(fresh_db, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "k@outreach-example.com")
    assert send_guard.unpause_blockers() == []
    send_guard.set_paused(False)
    assert send_guard.is_paused() is False


def test_pause_always_allowed(fresh_db, monkeypatch):
    send_guard.set_paused(True)
    assert db.get_setting("sending_paused") == "1"
    assert send_guard.is_paused() is True
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "k@outreach-example.com")
    send_guard.set_paused(False)
    send_guard.set_paused(True)
    assert send_guard.is_paused() is True


def test_status_shape(fresh_db):
    s = send_guard.status()
    assert s["paused"] is True
    assert s["unpause_blockers"]
    assert s["outreach"] == {"from_email": "", "domain": ""}


def test_settings_table_is_schema_v18_and_rerun_safe(fresh_db):
    import sqlite3
    db.init_db()
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 18
        cols = {row[1] for row in conn.execute("PRAGMA table_info(app_settings)")}
    finally:
        conn.close()
    assert {"key", "value", "updated_at"} <= cols
    db.set_setting("sending_paused", "1")
    db.set_setting("sending_paused", "0")
    assert db.get_setting("sending_paused") == "0"
    assert db.get_setting("nope", "fallback") == "fallback"


# ---- BaseSender chokepoint ---------------------------------------------------

def test_base_sender_send_email_refused_while_paused(fresh_db):
    sender = _RecordingSender()
    with pytest.raises(SendRefused) as exc:
        sender.send_email("x@y.com", "Subject", "Body")
    assert exc.value.code == "sending_paused"
    with pytest.raises(SendRefused):
        sender.send_designed_email("x@y.com", "Subject", "Text", "<p>Html</p>", [])
    assert sender.transport_calls == []


def test_base_sender_refuses_a_main_domain_from_when_unpaused(fresh_db):
    db.set_setting("sending_paused", "0")
    sender = _RecordingSender(from_email="k@mmga.agency")
    with pytest.raises(SendRefused) as exc:
        sender.send_email("x@y.com", "Subject", "Body")
    assert exc.value.code == "main_domain_sender"
    assert sender.transport_calls == []


def test_send_followup_returns_false_while_paused(fresh_db):
    sender = _RecordingSender()
    assert sender.send_followup("x@y.com", "Subject", "Body", in_reply_to="<a@b>") is False
    assert sender.transport_calls == []


# ---- routes ----------------------------------------------------------------

@pytest.fixture
def routes(fresh_db, monkeypatch):
    sender = _RecordingSender()
    monkeypatch.setattr(app_module, "ses", sender)
    monkeypatch.setattr(app_module, "get_sender", lambda: sender)
    monkeypatch.setattr(app_module.config, "MAILING_ADDRESS", "1 Example Road, Mumbai")
    monkeypatch.setattr(app_module.config, "DAILY_EMAIL_LIMIT", 50)
    return client_with_key(monkeypatch), sender


def _assert_paused(r):
    assert r.status_code == 423, r.text
    assert r.json()["detail"]["code"] == "sending_paused"


def test_api_send_423_while_paused(routes):
    from storage import import_store
    client, sender = routes
    lead_id = seed_lead(status="approved", subject="Stored subject", body="Stored body")
    r = client.post("/api/send", json={
        "email": "jane@acme.com", "subject": "S", "body": "B", "company": "Acme Bank",
        "website": "acme.com", "import_lead_id": lead_id, "acknowledge_warnings": False,
    })
    _assert_paused(r)
    assert sender.transport_calls == []
    assert import_store.get_lead(lead_id)["status"] == "approved"   # not claimed

    r = client.post("/api/send", json={
        "email": "owner@shop.com", "subject": "Your site", "body": "Hello there",
        "company": "Shop", "website": "shop.com",
    })
    _assert_paused(r)
    assert sender.transport_calls == []


def test_api_send_followup_423_while_paused(routes):
    client, sender = routes
    db.log_email("Acme", "acme.com", "jane@acme.com", "k@outreach-example.com",
                 "Hello", "Body", message_id="<orig@x.com>")
    history_id = db.get_email_history_by_message_id("<orig@x.com>")["id"]
    r = client.post("/api/send-followup", json={
        "history_id": history_id, "subject": "Re: Hello", "body": "Just following up",
    })
    _assert_paused(r)
    assert sender.transport_calls == []


def test_api_social_send_423_while_paused(routes):
    client, sender = routes
    r = client.post("/api/social/send", json={
        "company": "Acme", "target": "jane@acme.com", "subject": "Your feed", "body": "Hello there",
    })
    _assert_paused(r)
    assert sender.transport_calls == []


def test_status_route_reports_paused_and_blockers(routes):
    client, _ = routes
    r = client.get("/api/sending/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["paused"] is True
    assert body["unpause_blockers"]
    assert body["outreach"]["from_email"] == ""


def test_pause_route_unpause_409_with_problems(routes):
    client, _ = routes
    r = client.post("/api/sending/pause", json={"paused": False})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "outreach_not_ready"
    assert detail["problems"]
    assert send_guard.is_paused() is True

    r = client.post("/api/sending/pause", json={"paused": True})
    assert r.status_code == 200, r.text
    assert r.json()["paused"] is True


def test_pause_route_unpauses_when_ready(routes, monkeypatch):
    client, _ = routes
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "k@outreach-example.com")
    r = client.post("/api/sending/pause", json={"paused": False})
    assert r.status_code == 200, r.text
    assert r.json()["paused"] is False


def test_a_refusal_after_the_claim_puts_the_import_lead_back(routes, monkeypatch):
    """The route guard passed, then sending was paused before the transport:
    BaseSender refuses and the lead goes back to approved, not failed."""
    from storage import import_store
    client, sender = routes
    calls = {"n": 0}
    real_check = send_guard.check

    def pass_once_then_real(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return real_check(*a, **k)

    monkeypatch.setattr(send_guard, "check", pass_once_then_real)
    lead_id = seed_lead(status="approved", subject="Stored subject", body="Stored body")
    r = client.post("/api/send", json={
        "email": "jane@acme.com", "subject": "S", "body": "B", "company": "Acme Bank",
        "website": "acme.com", "import_lead_id": lead_id, "acknowledge_warnings": False,
    })
    _assert_paused(r)
    assert sender.transport_calls == []
    lead = import_store.get_lead(lead_id)
    assert lead["status"] == "approved" and not lead["sent_at"]


# ---- scheduler, warm-up ------------------------------------------------------

class _Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def record(*a, **k):
            self.calls.append(name)
            return {} if name in ("check_quota", "get_stats") else []
        return record


def test_run_batch_and_run_followups_do_nothing_while_paused(fresh_db, monkeypatch):
    import main as main_module
    sheets, ses = _Recorder(), _Recorder()
    monkeypatch.setattr(main_module, "sheets", sheets)
    monkeypatch.setattr(main_module, "ses", ses)
    asyncio.run(main_module.run_batch())
    asyncio.run(main_module.run_followups())
    assert sheets.calls == []
    assert ses.calls == []


def test_warmup_send_refused_while_paused(fresh_db, monkeypatch):
    import warmup_send
    sender = _RecordingSender()
    monkeypatch.setattr(warmup_send, "_load_recipients", lambda: ["a@b.com", "c@d.com"])
    monkeypatch.setattr(warmup_send, "get_sender", lambda: sender)
    monkeypatch.setattr(warmup_send.time, "sleep", lambda s: None)
    warmup_send.run_warmup()
    assert sender.transport_calls == []


# ---- source checks ---------------------------------------------------------

def test_guard_is_called_through_the_module_attribute():
    for rel in ("app.py", "emailer/base_sender.py", "main.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "from emailer.send_guard import" not in src, rel
        assert "send_guard." in src, rel


def test_frontend_banner_rendered_on_every_view():
    app_src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert re.search(r"^import SendingBanner from '\./SendingBanner(\.jsx)?';$", app_src, re.M)
    banner_lines = [line for line in app_src.splitlines() if "<SendingBanner" in line]
    assert banner_lines, "App.jsx never renders <SendingBanner"
    for line in banner_lines:
        assert "currentView" not in line
    # rendered above <main>, i.e. outside every per view block
    assert app_src.index("<SendingBanner") < app_src.index("<main")

    banner_src = (ROOT / "frontend" / "src" / "SendingBanner.jsx").read_text(encoding="utf-8")
    assert "/api/sending/status" in banner_src
    assert "/api/sending/pause" in banner_src
    assert re.search(r"disabled=\{[^}]*unpause_blockers\.length", banner_src)
    assert "window.confirm" in banner_src
