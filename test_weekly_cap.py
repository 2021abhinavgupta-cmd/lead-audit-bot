"""Weekly send cap (Monday 00:00 Asia/Kolkata reset, owner editable) and the
legacy cold-send guard (Task 3 of the outreach rework).

Every test opts in to the real guard; sending is unpaused and the outreach
sender configured through monkeypatch, on a fresh database in tmp_path.
"""
import inspect
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import app as app_module
import config
from emailer import send_guard
from emailer.base_sender import BaseSender
from emailer.send_guard import SendRefused
from storage import db, import_store
from import_test_support import client_with_key, make_outreach_ready, seed_lead, use_temp_db

pytestmark = pytest.mark.real_send_guard

ROOT = Path(__file__).parent
OUTREACH = "k@outreach-example.com"


class _RecordingSender(BaseSender):
    """A real BaseSender whose transport only records what reached it."""
    provider_name = "recording"

    def __init__(self, from_email=OUTREACH):
        super().__init__(from_email=from_email)
        self.transport_calls = []

    def _transport_send(self, msg, to_email):
        self.transport_calls.append(to_email)

    def check_quota(self):
        return {"Max24HourSend": 100, "SentLast24Hours": 0, "Remaining": 100}


@pytest.fixture
def ready(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "MAIN_SENDING_DOMAINS", ["mmga.agency"], raising=False)
    monkeypatch.setattr(config, "OUTREACH_REQUIRED", True, raising=False)
    monkeypatch.setattr(config, "REPLY_TO_EMAIL", "", raising=False)
    monkeypatch.setattr(config, "FROM_EMAIL", OUTREACH, raising=False)
    monkeypatch.setattr(config, "DAILY_EMAIL_LIMIT", 50, raising=False)
    monkeypatch.setattr(config, "WEEKLY_SEND_CAP", 30, raising=False)
    monkeypatch.setattr(config, "WEEKLY_SEND_WARN", None, raising=False)
    monkeypatch.setattr(config, "LEGACY_COLD_SENDS", False, raising=False)
    make_outreach_ready(monkeypatch, OUTREACH)
    db.set_setting("sending_paused", "0")
    return tmp_path


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _insert_rows(n: int, when: datetime | str, *, followup_of=None, variant="classic"):
    stamp = when if isinstance(when, str) else when.strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db.DB_PATH)
    for i in range(n):
        conn.execute(
            "INSERT INTO email_history (timestamp, company, target_email, sender_email, subject, body, "
            "variant, followup_of) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (stamp, f"Co {i}", f"lead{i}@shop{i}.com", OUTREACH, "S", "B", variant, followup_of),
        )
    conn.commit()
    conn.close()


def _insert_reply(from_email: str, *, is_auto=0, is_bounce=0, target_email=None):
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute(
        "INSERT INTO email_replies (reply_message_id, from_email, target_email, subject, is_auto, is_bounce) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (f"<r-{from_email}-{is_auto}-{is_bounce}@x>", from_email, target_email or from_email,
         "Re: hi", is_auto, is_bounce),
    )
    conn.commit()
    conn.close()


# ---- the week boundary -----------------------------------------------------

def test_week_starts_monday_midnight_ist():
    # Wednesday 08:30 IST -> Monday 16 Nov 00:00 IST = Sunday 15 Nov 18:30 UTC
    assert send_guard.week_start_utc(datetime(2026, 11, 18, 3, 0)) == datetime(2026, 11, 15, 18, 30)
    # Sunday 23:59 IST is still the previous week
    assert send_guard.week_start_utc(datetime(2026, 11, 15, 18, 29)) == datetime(2026, 11, 8, 18, 30)
    # exactly Monday 00:00 IST starts the new week
    assert send_guard.week_start_utc(datetime(2026, 11, 15, 18, 30)) == datetime(2026, 11, 15, 18, 30)
    start = send_guard.week_start_utc()
    assert start.tzinfo is None and start <= _utc_now()


def test_count_emails_sent_since(ready):
    _insert_rows(2, "2026-11-15 18:30:00")
    _insert_rows(3, "2026-11-15 18:29:59")
    assert db.count_emails_sent_since("2026-11-15 18:30:00") == 2


def test_weekly_usage_warns_at_25_blocks_at_30(ready):
    now = datetime(2026, 11, 18, 3, 0)
    _insert_rows(24, "2026-11-16 10:00:00")
    u = send_guard.weekly_usage(now)
    assert (u["sent"], u["cap"], u["warn_at"]) == (24, 30, 25)
    assert u["warning"] is False and u["blocked"] is False and u["remaining"] == 6

    _insert_rows(1, "2026-11-16 10:00:00")
    u = send_guard.weekly_usage(now)
    assert u["sent"] == 25 and u["warning"] is True and u["blocked"] is False

    _insert_rows(5, "2026-11-17 10:00:00")
    u = send_guard.weekly_usage(now)
    assert u["sent"] == 30 and u["blocked"] is True and u["remaining"] == 0
    assert u["week_start_ist"].startswith("2026-11-16T00:00")
    assert u["resets_at_ist"].startswith("2026-11-23T00:00")


def test_rows_before_monday_ist_do_not_count(ready):
    now = datetime(2026, 11, 18, 3, 0)
    _insert_rows(1, "2026-11-15 18:29:00")   # Sunday 23:59 IST: last week
    _insert_rows(1, "2026-11-15 18:30:00")   # Monday 00:00 IST: this week
    assert send_guard.weekly_usage(now)["sent"] == 1


# ---- the owner-editable cap --------------------------------------------------

def test_cap_defaults_to_30_with_derived_warning(ready):
    assert send_guard.weekly_cap() == 30
    assert send_guard.weekly_warn_at(30) == 25


def test_cap_falls_back_to_env_value(ready, monkeypatch):
    monkeypatch.setattr(config, "WEEKLY_SEND_CAP", 48)
    assert send_guard.weekly_cap() == 48
    assert send_guard.weekly_usage()["warn_at"] == 40   # floor(48 * 5 / 6)


def test_owner_setting_wins_over_env(ready, monkeypatch):
    monkeypatch.setattr(config, "WEEKLY_SEND_CAP", 48)
    send_guard.set_weekly_cap(120)
    assert db.get_setting("weekly_send_cap") == "120"
    u = send_guard.weekly_usage()
    assert u["cap"] == 120 and u["warn_at"] == 100


def test_explicit_warn_env_overrides_the_derived_threshold(ready, monkeypatch):
    monkeypatch.setattr(config, "WEEKLY_SEND_WARN", 10)
    assert send_guard.weekly_warn_at(30) == 10
    assert send_guard.weekly_warn_at(5) == 5   # never above the cap


@pytest.mark.parametrize("bad", [0, -1, 501, 10_000])
def test_set_weekly_cap_rejects_out_of_range(ready, bad):
    with pytest.raises(ValueError):
        send_guard.set_weekly_cap(bad)
    assert db.get_setting("weekly_send_cap") is None


@pytest.mark.parametrize("stored", ["abc", "0", "501", ""])
def test_a_bad_stored_cap_falls_back(ready, stored):
    db.set_setting("weekly_send_cap", stored)
    assert send_guard.weekly_cap() == 30


def test_a_cap_below_this_weeks_count_blocks_at_once(ready):
    _insert_rows(12, _utc_now())
    send_guard.set_weekly_cap(10)
    with pytest.raises(SendRefused) as exc:
        send_guard.check(OUTREACH, "x@y.com")
    assert exc.value.code == "weekly_cap"


# ---- check() -----------------------------------------------------------------

def test_check_raises_weekly_cap_at_30(ready):
    _insert_rows(29, _utc_now())
    send_guard.check(OUTREACH, "x@y.com")   # 29 of 30: still allowed
    _insert_rows(1, _utc_now())
    with pytest.raises(SendRefused) as exc:
        send_guard.check(OUTREACH, "x@y.com")
    assert exc.value.code == "weekly_cap" and exc.value.http_status == 429
    detail = exc.value.to_detail()
    assert detail["code"] == "weekly_cap" and detail["message"]
    assert detail["sent"] == 30 and detail["cap"] == 30 and detail["remaining"] == 0


def test_check_raises_daily_cap(ready, monkeypatch):
    monkeypatch.setattr(config, "DAILY_EMAIL_LIMIT", 3)
    _insert_rows(3, _utc_now())
    with pytest.raises(SendRefused) as exc:
        send_guard.check(OUTREACH, "x@y.com")
    assert exc.value.code == "daily_cap" and exc.value.http_status == 429


def test_paused_wins_over_the_caps(ready):
    _insert_rows(30, _utc_now())
    db.set_setting("sending_paused", "1")
    with pytest.raises(SendRefused) as exc:
        send_guard.check(OUTREACH, "x@y.com")
    assert exc.value.code == "sending_paused" and exc.value.http_status == 423


def test_caps_apply_even_without_outreach_required(ready, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_REQUIRED", False)
    _insert_rows(30, _utc_now())
    with pytest.raises(SendRefused) as exc:
        send_guard.check("anyone@else.com", "x@y.com")
    assert exc.value.code == "weekly_cap"


def test_followups_count_toward_weekly_cap(ready):
    _insert_rows(28, _utc_now())
    _insert_rows(2, _utc_now(), followup_of=1, variant="followup-ai")
    assert send_guard.weekly_usage()["sent"] == 30
    sender = _RecordingSender()
    # a follow-up is refused by the same check (send_followup returns False)
    assert sender.send_followup("x@y.com", "Hello", "Just checking", in_reply_to="<a@b>") is False
    with pytest.raises(SendRefused):
        sender.send_email("x@y.com", "Hello", "Body")
    assert sender.transport_calls == []


# ---- legacy cold guard ---------------------------------------------------------

def test_has_genuine_reply_from(ready):
    _insert_reply("Owner@Shop.com")
    _insert_reply("ooo@shop.com", is_auto=1)
    _insert_reply("bounce@shop.com", is_bounce=1)
    assert db.has_genuine_reply_from("owner@shop.com") is True
    assert db.has_genuine_reply_from(" OWNER@shop.com ") is True
    assert db.has_genuine_reply_from("ooo@shop.com") is False
    assert db.has_genuine_reply_from("bounce@shop.com") is False
    assert db.has_genuine_reply_from("nobody@shop.com") is False
    assert db.has_genuine_reply_from("") is False


def test_legacy_route_refuses_cold_recipient(ready):
    with pytest.raises(SendRefused) as exc:
        send_guard.check_legacy_route("cold@shop.com", sector="")
    assert exc.value.code == "legacy_cold_disabled" and exc.value.http_status == 409


def test_legacy_route_allows_recipient_who_replied(ready):
    _insert_reply("warm@shop.com")
    send_guard.check_legacy_route("warm@shop.com")
    # matched on the address we mailed (target_email) too
    _insert_reply("someone-else@shop.com", target_email="mailed@shop.com")
    send_guard.check_legacy_route("mailed@shop.com")


def test_legacy_cold_sends_setting_allows_cold(ready, monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COLD_SENDS", True)
    send_guard.check_legacy_route("cold@shop.com", sector="Dentist")


def test_agriculture_and_textile_never_cold_even_with_legacy_enabled(ready, monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COLD_SENDS", True)
    for sector in ("agriculture", "Textile", " AGRICULTURE "):
        with pytest.raises(SendRefused) as exc:
            send_guard.check_legacy_route("cold@farm.com", sector=sector)
        assert exc.value.code == "legacy_cold_disabled"
    # someone who replied is not a cold email, whatever the sector
    _insert_reply("farmer@farm.com")
    send_guard.check_legacy_route("farmer@farm.com", sector="agriculture")


def test_legacy_cold_sends_defaults_off():
    assert inspect.getsource(config).count('LEGACY_COLD_SENDS = ') == 1
    assert re.search(r'LEGACY_COLD_SENDS = .*"false"', inspect.getsource(config))


class _FakeSheets:
    def __init__(self, leads):
        self.leads = leads
        self.status = {}
        self.message_ids = {}

    def get_approved_leads(self):
        return list(self.leads)

    def update_status(self, row, status):
        self.status[row] = status

    def set_message_id(self, row, message_id):
        self.message_ids[row] = message_id


def _run_send_approved(monkeypatch, leads, sender):
    import asyncio
    import send_approved

    sheets = _FakeSheets(leads)
    monkeypatch.setattr(send_approved, "get_sender", lambda: sender)
    monkeypatch.setattr(send_approved, "SheetsStorage", lambda: sheets)

    async def _no_shots(website, company):
        return None, "", {}
    monkeypatch.setattr(send_approved, "generate_audit_screenshot", _no_shots)
    asyncio.run(send_approved.send_approved_emails())
    return sheets


def _sheet_lead(email, row, company="Co"):
    return {"Company": company, "Email": email, "Email Subject": "Hello", "Email Body": "Body text",
            "Website": "", "row_number": row}


def test_send_approved_skips_cold_recipients_and_logs_sends(ready, monkeypatch, capsys):
    _insert_reply("warm@shop.com")
    sender = _RecordingSender()
    sheets = _run_send_approved(monkeypatch, [
        _sheet_lead("cold@shop.com", 2, "Cold"), _sheet_lead("warm@shop.com", 3, "Warm"),
    ], sender)
    assert sender.transport_calls == ["warm@shop.com"]
    assert 2 not in sheets.status            # skipped, row left as it was
    assert sheets.status[3] == "emailed"
    assert "cold@shop.com" in capsys.readouterr().out   # the skip is printed
    rows = db.get_email_history()
    assert len(rows) == 1
    row = rows[0]
    assert row["target_email"] == "warm@shop.com" and row["variant"] == "sheets-approved"
    assert row["sender_email"] == OUTREACH and row["message_id"] == sheets.message_ids[3]
    assert send_guard.weekly_usage()["sent"] == 1


def test_send_approved_stops_at_the_weekly_cap(ready, monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COLD_SENDS", True)
    _insert_rows(29, _utc_now())
    sender = _RecordingSender()
    sheets = _run_send_approved(monkeypatch, [
        _sheet_lead("a@shop.com", 2), _sheet_lead("b@shop.com", 3), _sheet_lead("c@shop.com", 4),
    ], sender)
    # the 30th send goes out and is logged, so the next one is refused and the run stops
    assert sender.transport_calls == ["a@shop.com"]
    assert sheets.status == {2: "emailed"}
    assert send_guard.weekly_usage()["sent"] == 30


def test_api_send_log_failure_after_a_real_send_still_reports_sent(routes, monkeypatch):
    client, sender = routes
    _insert_reply("owner@shop.com")

    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(app_module.db, "log_email", boom)
    r = client.post("/api/send", json={
        "email": "owner@shop.com", "subject": "Your site", "body": "Hello there",
        "company": "Shop", "website": "shop.com",
    })
    assert r.status_code == 200, r.text
    assert sender.transport_calls == ["owner@shop.com"]


# ---- routes ----------------------------------------------------------------------

@pytest.fixture
def routes(ready, monkeypatch):
    sender = _RecordingSender()
    monkeypatch.setattr(app_module, "ses", sender)
    monkeypatch.setattr(app_module, "get_sender", lambda: sender)
    monkeypatch.setattr(app_module.config, "MAILING_ADDRESS", "1 Example Road, Mumbai")
    return client_with_key(monkeypatch), sender


def test_api_send_returns_409_legacy_cold_disabled_for_dashboard_and_import(routes):
    client, sender = routes
    r = client.post("/api/send", json={
        "email": "owner@shop.com", "subject": "Your site", "body": "Hello there",
        "company": "Shop", "website": "shop.com",
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "legacy_cold_disabled"

    lead_id = seed_lead(status="approved", subject="Stored subject", body="Stored body")
    r = client.post("/api/send", json={
        "email": "jane@acme.com", "subject": "S", "body": "B", "company": "Acme Bank",
        "website": "acme.com", "import_lead_id": lead_id, "acknowledge_warnings": True,
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "legacy_cold_disabled"
    lead = import_store.get_lead(lead_id)
    assert lead["status"] == "approved" and not lead["sent_at"]   # not claimed
    assert sender.transport_calls == []


def test_api_send_to_a_recipient_who_replied_goes_out(routes):
    client, sender = routes
    _insert_reply("owner@shop.com")
    r = client.post("/api/send", json={
        "email": "owner@shop.com", "subject": "Your site", "body": "Hello there",
        "company": "Shop", "website": "shop.com",
    })
    assert r.status_code == 200, r.text
    assert sender.transport_calls == ["owner@shop.com"]


def test_api_send_refuses_a_cold_address_on_the_to_line(routes):
    client, sender = routes
    _insert_reply("owner@shop.com")
    r = client.post("/api/send", json={
        "email": "owner@shop.com", "extra_emails": ["manager@shop.com"],
        "subject": "Your site", "body": "Hello there", "company": "Shop", "website": "shop.com",
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "legacy_cold_disabled"
    assert sender.transport_calls == []


def test_api_send_weekly_cap_429_with_code(routes):
    client, sender = routes
    _insert_reply("owner@shop.com")
    _insert_rows(30, _utc_now())
    r = client.post("/api/send", json={
        "email": "owner@shop.com", "subject": "Your site", "body": "Hello there",
        "company": "Shop", "website": "shop.com",
    })
    assert r.status_code == 429, r.text
    assert r.json()["detail"]["code"] == "weekly_cap"
    assert sender.transport_calls == []


def test_api_send_daily_cap_keeps_the_legacy_message(routes, monkeypatch):
    client, sender = routes
    monkeypatch.setattr(app_module.config, "DAILY_EMAIL_LIMIT", 2)
    _insert_rows(2, _utc_now())
    r = client.post("/api/send", json={
        "email": "owner@shop.com", "subject": "Your site", "body": "Hello there",
        "company": "Shop", "website": "shop.com",
    })
    assert r.status_code == 429, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail.startswith("Daily sending limit reached (2/2 in the last 24h).")

    db.log_email("Acme", "acme.com", "jane@acme.com", OUTREACH, "Hello", "Body", message_id="<o@x>")
    history_id = db.get_email_history_by_message_id("<o@x>")["id"]
    r = client.post("/api/send-followup", json={
        "history_id": history_id, "subject": "Re: Hello", "body": "Just following up",
    })
    assert r.status_code == 429, r.text
    assert r.json()["detail"] == "Daily sending limit reached (3/2 in the last 24h)."
    assert sender.transport_calls == []


def test_followup_route_refuses_a_cold_recipient(routes):
    client, sender = routes
    db.log_email("Farm", "farm.com", "cold@farm.com", OUTREACH, "Hello", "Body",
                 message_id="<f@x>", sector="agriculture")
    history_id = db.get_email_history_by_message_id("<f@x>")["id"]
    r = client.post("/api/send-followup", json={
        "history_id": history_id, "subject": "Re: Hello", "body": "Just following up",
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "legacy_cold_disabled"
    assert sender.transport_calls == []


def test_social_send_refuses_a_cold_recipient(routes):
    client, sender = routes
    r = client.post("/api/social/send", json={
        "company": "Acme", "target": "jane@acme.com", "subject": "Your feed", "body": "Hello there",
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "legacy_cold_disabled"
    assert sender.transport_calls == []


def test_social_send_logs_history_row(routes, monkeypatch):
    client, _ = routes
    monkeypatch.setattr(config, "LEGACY_COLD_SENDS", True)

    class _FakeSender:
        from_email = OUTREACH
        reply_to = OUTREACH

        def send_email(self, to_email, subject, body, **kw):
            return "<social-1@outreach-example.com>"

    monkeypatch.setattr(app_module, "get_sender", lambda: _FakeSender())
    r = client.post("/api/social/send", json={
        "company": "Acme", "target": "jane@acme.com", "subject": "Your feed", "body": "Hello there",
    })
    assert r.status_code == 200, r.text
    assert r.json()["sent"] is True
    rows = db.get_email_history()
    assert len(rows) == 1
    row = rows[0]
    assert row["variant"] == "social-email"
    assert row["sender_email"] == OUTREACH
    assert row["target_email"] == "jane@acme.com" and row["company"] == "Acme"
    assert row["message_id"] == "<social-1@outreach-example.com>"
    assert send_guard.weekly_usage()["sent"] == 1


def test_status_route_reports_weekly_and_daily(routes):
    client, _ = routes
    _insert_rows(26, _utc_now())
    r = client.get("/api/sending/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["weekly"]["sent"] == 26 and body["weekly"]["cap"] == 30
    assert body["weekly"]["warn_at"] == 25 and body["weekly"]["warning"] is True
    assert body["weekly"]["blocked"] is False and body["weekly"]["remaining"] == 4
    assert body["daily"]["sent"] == 26 and body["daily"]["limit"] == 50


def test_weekly_cap_route_sets_the_cap(routes):
    client, _ = routes
    r = client.post("/api/sending/weekly-cap", json={"cap": 60})
    assert r.status_code == 200, r.text
    assert r.json()["weekly"]["cap"] == 60 and r.json()["weekly"]["warn_at"] == 50
    assert db.get_setting("weekly_send_cap") == "60"


@pytest.mark.parametrize("bad", [0, 501, -5, True, False, "45", 45.0, 45.5, None])
def test_weekly_cap_route_422_out_of_range(routes, bad):
    client, _ = routes
    r = client.post("/api/sending/weekly-cap", json={"cap": bad})
    assert r.status_code == 422, r.text
    assert db.get_setting("weekly_send_cap") is None


def test_weekly_cap_route_is_authenticated_and_rate_limited():
    src = inspect.getsource(app_module.sending_weekly_cap)
    assert "require_api_key" in src and "rate_limit(" in src


def test_import_status_reports_the_weekly_remaining(routes):
    client, _ = routes
    _insert_rows(27, _utc_now())
    body = client.get("/api/import/status").json()
    assert body["remaining"] == 23           # daily, unchanged
    assert body["weekly"]["remaining"] == 3
    assert body["send_remaining"] == 3       # the smaller of the two


# ---- frontend ----------------------------------------------------------------------

def test_banner_shows_weekly_counter_and_amber_at_warn():
    src = (ROOT / "frontend" / "src" / "SendingBanner.jsx").read_text(encoding="utf-8")
    for needle in ("weekly.sent", "weekly.cap", "weekly.warning", "/api/sending/weekly-cap",
                   "sent this week"):
        assert needle in src, needle
    assert ("A new domain should start slow: about 5 to 10 a day for the first 2 weeks, then "
            "30 to 50 a day per mailbox. Going much higher from one mailbox sends more mail to spam.") in src


def _src(name):
    return (ROOT / "frontend" / "src" / name).read_text(encoding="utf-8")


def test_send_loops_stop_on_the_cap_and_refusal_codes():
    helper = _src("apiErrors.js")
    for code in ("'weekly_cap'", "'daily_cap'", "'sending_paused'", "'legacy_cold_disabled'",
                 "'main_domain_sender'", "'outreach_sender_missing'"):
        assert code in helper, code
    assert "status === 423" in helper
    app_src, import_src = _src("App.jsx"), _src("ImportView.jsx")
    for src in (app_src, import_src):
        assert "from './apiErrors'" in src
        assert "stopsTheRun(err)" in src
    assert "'weekly_cap'" in app_src    # its own "resets Monday" stop note
    assert "send_remaining" in import_src
    # ImportView reuses the shared helper instead of its own copy
    assert "const errText" not in import_src


def test_only_the_review_warning_409_offers_send_anyway():
    helper = _src("apiErrors.js")
    body = helper[helper.index("export function isReviewWarning"):]
    body = body[:body.index("\n}\n")]
    assert "!d.code" in body and "Array.isArray(d.warnings)" in body
    app_src = _src("App.jsx")
    fn = app_src[app_src.index("const sendWithAcknowledgement"):]
    fn = fn[:fn.index("\n  };\n")]
    assert "if (!isReviewWarning(err)) throw err;" in fn
    assert "status !== 409" not in fn


def test_send_error_alerts_render_object_details():
    app_src = _src("App.jsx")
    for prefix in ("Failed to send email: ", "Failed to send draft email: ", "Send failed: ",
                   "Could not send the follow-up: "):
        assert f"alert(`{prefix}${{errText(err)}}`)" in app_src, prefix
    helper = _src("apiErrors.js")
    assert "d.message" in helper and "Array.isArray(d)" in helper


# ---- final review fixes: main domain always refused, no third email ----------

def test_main_domain_from_or_reply_to_refused_even_without_outreach_required(ready, monkeypatch):
    """OUTREACH_REQUIRED=false only relaxes "must equal the outreach domain";
    nothing ever goes out From (or with replies to) a main domain."""
    monkeypatch.setattr(config, "OUTREACH_REQUIRED", False)
    for sender in ("kshitij@mmga.agency", "Kshitij <k@mail.mmga.agency>"):
        with pytest.raises(SendRefused) as exc:
            send_guard.check(sender, "x@y.com")
        assert exc.value.code == "main_domain_sender" and exc.value.http_status == 409
    with pytest.raises(SendRefused) as exc:
        send_guard.check("k@other-domain.com", "x@y.com", reply_to="k@mmga.agency")
    assert exc.value.code == "main_domain_sender"
    # any other From is allowed without OUTREACH_REQUIRED (it is not the outreach domain)
    send_guard.check("k@other-domain.com", "x@y.com", reply_to="k@other-domain.com")


def test_main_domain_sender_never_reaches_the_transport_without_outreach_required(ready, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_REQUIRED", False)
    sender = _RecordingSender(from_email="kshitij@mmga.agency")
    with pytest.raises(SendRefused):
        sender.send_email("x@y.com", "Hello", "Body")
    assert sender.send_followup("x@y.com", "Hello", "Body", in_reply_to="<a@b>") is False
    assert sender.transport_calls == []


def _touched_outreach_lead(email, status="sent_1", **extra):
    from outreach import store
    fields = {"company": "Glow Co", "email": email, "instagram_handle": "glowco",
              "industry": "d2c_ecommerce", "geography": "india", "status": status}
    fields.update(extra)
    return store.create_lead(fields)


@pytest.mark.parametrize("status,extra", [
    ("sent_1", {"touch1_sent_at": "2026-11-16 04:30:00"}),
    ("sending_2", {"touch1_sent_at": "2026-11-16 04:30:00"}),
    ("inactive", {"touch1_sent_at": "2026-11-16 04:30:00", "touch2_sent_at": "2026-11-19 05:00:00"}),
    ("check_delivery", {}),
    ("sending_1", {}),
    ("replied_manual", {"touch1_sent_at": "2026-11-16 04:30:00"}),
    ("unsubscribed", {"touch1_sent_at": "2026-11-16 04:30:00"}),
    ("failed", {"reached_transport": True}),
])
def test_legacy_route_refuses_a_touched_outreach_lead_whatever_legacy_cold_sends(ready, monkeypatch, status, extra):
    _touched_outreach_lead("Founder@GlowCo.in", status=status, **extra)
    _insert_reply("founder@glowco.in")   # even a reply does not open the legacy routes
    for legacy in (False, True):
        monkeypatch.setattr(config, "LEGACY_COLD_SENDS", legacy)
        with pytest.raises(SendRefused) as exc:
            send_guard.check_legacy_route(" founder@glowco.in ")
        assert exc.value.code == "outreach_lead_touched" and exc.value.http_status == 409


def test_legacy_route_ignores_untouched_outreach_leads(ready):
    _touched_outreach_lead("founder@glowco.in", status="ready")
    _touched_outreach_lead("founder@glowco.in", status="replied_manual")   # replied before any touch
    _insert_reply("founder@glowco.in")
    send_guard.check_legacy_route("founder@glowco.in")


def test_no_third_email_via_the_legacy_send_routes(routes, monkeypatch):
    """An outreach lead that had day 1 and day 4 (or replied) can never get a
    third email from /api/send or /api/send-followup."""
    client, sender = routes
    monkeypatch.setattr(config, "LEGACY_COLD_SENDS", True)
    _touched_outreach_lead("founder@glowco.in", status="inactive",
                           touch1_sent_at="2026-11-16 04:30:00", touch2_sent_at="2026-11-19 05:00:00")
    _insert_reply("founder@glowco.in")
    r = client.post("/api/send", json={
        "email": "founder@glowco.in", "subject": "Your site", "body": "Hello there",
        "company": "Glow Co", "website": "glowco.in",
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "outreach_lead_touched"
    db.log_email("Glow Co", "glowco.in", "founder@glowco.in", OUTREACH, "Hello", "Body", message_id="<g@x>")
    history_id = db.get_email_history_by_message_id("<g@x>")["id"]
    r = client.post("/api/send-followup", json={
        "history_id": history_id, "subject": "Re: Hello", "body": "Just following up",
    })
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "outreach_lead_touched"
    assert sender.transport_calls == []
