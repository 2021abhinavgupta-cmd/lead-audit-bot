"""Outreach sender identity (Task 2 of the outreach rework).

The outreach mailbox (SMTP or SES, its own From / Reply-To / IMAP) becomes the
only sender the app uses, and sending cannot resume until it is fully set up.
No network: smtplib / imaplib / boto are replaced with recording fakes.
Every address here is a placeholder: the "main" domain is configured as
main-example.com for these tests, standing in for the agency's real domain.
"""
import re
import smtplib
from pathlib import Path

import pytest

import config
from emailer import get_sender, outreach_config, send_guard
from emailer.base_sender import BaseSender
from emailer.send_guard import SendRefused
from emailer.ses_sender import SESSender
from emailer.smtp_sender import SMTPSender
from import_test_support import make_outreach_ready, use_temp_db

ROOT = Path(__file__).parent
OUTREACH = "sender@outreach-example.com"
NAME = "Alex Sender"
MAIN_DOMAIN = "main-example.com"
MAIN = f"owner@{MAIN_DOMAIN}"
LEGACY_REPLIES = f"replies@{MAIN_DOMAIN}"


@pytest.fixture(autouse=True)
def _main_domain(monkeypatch):
    monkeypatch.setattr(config, "MAIN_SENDING_DOMAINS", [MAIN_DOMAIN])
    monkeypatch.setattr(config, "OUTREACH_REQUIRED", True)


@pytest.fixture
def ready(monkeypatch):
    make_outreach_ready(monkeypatch, OUTREACH)
    monkeypatch.setattr(config, "OUTREACH_FROM_NAME", NAME)
    monkeypatch.setattr(config, "FROM_EMAIL", MAIN)
    monkeypatch.setattr(config, "REPLY_TO_EMAIL", LEGACY_REPLIES)
    return OUTREACH


@pytest.fixture
def fresh_db(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    return tmp_path


# ---- fakes -------------------------------------------------------------------

class FakeSMTP:
    instances = []
    fail_first_send_with = None

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.calls = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self, *a):
        self.calls.append("ehlo")

    def starttls(self, *a, **k):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.calls.append(("send_message", from_addr, to_addrs))
        if FakeSMTP.fail_first_send_with is not None and len(FakeSMTP.instances) == 1:
            raise FakeSMTP.fail_first_send_with

    def sendmail(self, *a, **k):
        self.calls.append("sendmail")

    def quit(self):
        self.calls.append("quit")


class FakeIMAPConn:
    def __init__(self, host, port=993, **kw):
        self.host = host
        self.calls = []

    def login(self, user, password):
        self.calls.append(("login", user))

    def select(self, mailbox="INBOX", readonly=False):
        self.calls.append(("select", mailbox, readonly))
        return ("OK", [b"3"])

    def search(self, *a):
        self.calls.append("search")
        return ("OK", [b""])

    def fetch(self, *a):
        self.calls.append("fetch")
        return ("OK", [])

    def logout(self):
        self.calls.append("logout")


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail_first_send_with = None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr("emailer.base_sender.db.is_suppressed", lambda email: False)
    monkeypatch.setattr("emailer.base_sender.time.sleep", lambda s: None)
    return FakeSMTP


# ---- sender selection and identity --------------------------------------------

def test_get_sender_returns_outreach_smtp_sender_when_configured(ready):
    sender = get_sender()
    assert isinstance(sender, SMTPSender)
    assert sender.from_email == OUTREACH
    assert sender.provider_name == "SMTP"


def test_get_sender_returns_legacy_sender_without_outreach_address(monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "")
    monkeypatch.setattr(config, "EMAIL_PROVIDER", "ses")
    assert isinstance(get_sender(), SESSender)


def test_from_header_has_display_name_and_reply_to_is_outreach(ready, monkeypatch):
    monkeypatch.setattr(config, "APP_BASE_URL", "")
    sender = get_sender()
    msg = sender._build_initial_message("lead@shop-example.com", "Subj", "Body", "<x@y>")
    assert msg["From"] == f"{NAME} <{OUTREACH}>"
    assert msg["Reply-To"] == OUTREACH
    assert f"mailto:{OUTREACH}?subject=Unsubscribe" in msg["List-Unsubscribe"]
    assert MAIN_DOMAIN not in msg["List-Unsubscribe"]
    followup = sender._build_followup_message("lead@shop-example.com", "Re: Subj", "Body")
    assert followup["From"] == f"{NAME} <{OUTREACH}>"
    assert followup["Reply-To"] == OUTREACH
    assert followup["Message-ID"].rstrip(">").endswith("@outreach-example.com")
    designed = sender._build_designed_message("lead@shop-example.com", "S", "T", "<p>H</p>", [], "<d@y>")
    assert designed["From"] == f"{NAME} <{OUTREACH}>"


def test_message_id_domain_is_the_outreach_domain(ready, fake_smtp):
    message_id = get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert re.fullmatch(r"<[^@]+@outreach-example\.com>", message_id)


def test_reply_to_override_wins_over_the_legacy_setting(monkeypatch):
    monkeypatch.setattr(config, "REPLY_TO_EMAIL", LEGACY_REPLIES)
    sender = BaseSender(OUTREACH, reply_to="replies@outreach-example.com")
    assert sender.reply_to == "replies@outreach-example.com"
    assert BaseSender(OUTREACH).reply_to == LEGACY_REPLIES   # unchanged legacy behaviour


def test_outreach_reply_to_defaults_to_the_from_address(ready, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_REPLY_TO", "")
    assert get_sender().reply_to == OUTREACH
    monkeypatch.setattr(config, "OUTREACH_REPLY_TO", "replies@outreach-example.com")
    assert get_sender().reply_to == "replies@outreach-example.com"


def test_identity_never_carries_a_secret(ready):
    blob = repr(outreach_config.identity()) + repr(outreach_config.readiness())
    assert "smtp-secret" not in blob and "imap-secret" not in blob


# ---- SMTP transport ----------------------------------------------------------

def test_smtp_sender_starttls_login_and_retry_on_4xx(ready, fake_smtp, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_SMTP_HOST", "smtp.example-host.com")
    monkeypatch.setattr(config, "OUTREACH_SMTP_PORT", 2525)
    fake_smtp.fail_first_send_with = smtplib.SMTPResponseException(421, b"Try again later")
    message_id = get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert message_id
    assert len(fake_smtp.instances) == 2, "a 4xx gets exactly one retry"
    first = fake_smtp.instances[0]
    assert (first.host, first.port) == ("smtp.example-host.com", 2525)
    assert first.calls.index("starttls") < first.calls.index(("login", OUTREACH, "smtp-secret"))
    sends = [c for c in fake_smtp.instances[1].calls if isinstance(c, tuple) and c[0] == "send_message"]
    assert sends == [("send_message", OUTREACH, ["lead@shop-example.com"])]


def test_smtp_sender_5xx_and_bad_login_are_not_retried(ready, fake_smtp, monkeypatch):
    fake_smtp.fail_first_send_with = smtplib.SMTPResponseException(550, b"Rejected")
    with pytest.raises(Exception, match="550"):
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 1

    fake_smtp.instances.clear()
    fake_smtp.fail_first_send_with = None

    def bad_login(self, user, password):
        raise smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
    monkeypatch.setattr(FakeSMTP, "login", bad_login)
    with pytest.raises(Exception) as exc:
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert "OUTREACH_SMTP_PASSWORD" in str(exc.value)
    assert "smtp-secret" not in str(exc.value)
    assert len(fake_smtp.instances) == 1


def test_smtp_sender_without_password_fails_loudly(fake_smtp):
    sender = SMTPSender(host="smtp.example-host.com", port=587, user=OUTREACH, password="", from_email=OUTREACH)
    with pytest.raises(Exception, match="not configured"):
        sender.send_email("lead@shop-example.com", "Subj", "Body")
    assert fake_smtp.instances == []


def test_smtp_sender_quota_uses_the_daily_limit(ready, monkeypatch):
    monkeypatch.setattr(config, "DAILY_EMAIL_LIMIT", 50)
    monkeypatch.setattr("emailer.smtp_sender.db.count_emails_sent_today", lambda: 12)
    assert get_sender().check_quota() == {"Max24HourSend": 50.0, "SentLast24Hours": 12.0, "Remaining": 38.0}


# ---- SES as the outreach transport ---------------------------------------------

def test_ses_sender_can_send_as_outreach_address(ready, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_PROVIDER", "ses")
    monkeypatch.setattr(config, "AWS_ACCESS_KEY", "AKIA-test")
    monkeypatch.setattr(config, "AWS_SECRET_KEY", "aws-secret")
    monkeypatch.setattr("emailer.base_sender.db.is_suppressed", lambda email: False)
    sender = get_sender()
    assert isinstance(sender, SESSender)
    calls = []

    class FakeClient:
        def send_raw_email(self, **kw):
            calls.append(kw)
    sender.client = FakeClient()
    assert sender.send_email("lead@shop-example.com", "Subj", "Body")
    assert calls[0]["Source"] == OUTREACH
    raw = calls[0]["RawMessage"]["Data"]
    assert f"From: {NAME} <{OUTREACH}>" in raw
    assert f"Reply-To: {OUTREACH}" in raw


def test_ses_sender_default_constructor_is_unchanged(monkeypatch):
    monkeypatch.setattr(config, "FROM_EMAIL", "legacy@example.com")
    assert SESSender().from_email == "legacy@example.com"


# ---- readiness and the unpause gate --------------------------------------------

def test_readiness_lists_every_missing_piece(monkeypatch):
    make_outreach_ready(monkeypatch, OUTREACH)
    assert outreach_config.readiness()["ready"] is True

    monkeypatch.setattr(config, "OUTREACH_SMTP_PASSWORD", "")
    monkeypatch.setattr(config, "OUTREACH_IMAP_PASSWORD", "")
    r = outreach_config.readiness()
    assert r["ready"] is False
    assert any("SMTP password" in p for p in r["problems"])
    assert any("IMAP" in p for p in r["problems"])
    assert r["imap_configured"] is False

    make_outreach_ready(monkeypatch, OUTREACH)
    monkeypatch.setattr(config, "OUTREACH_IMAP_HOST", "")
    r = outreach_config.readiness()
    assert r["problems"] and all("IMAP" in p for p in r["problems"])

    make_outreach_ready(monkeypatch, MAIN)
    r = outreach_config.readiness()
    assert any("main domain" in p for p in r["problems"])
    assert r["domain"] == MAIN_DOMAIN

    make_outreach_ready(monkeypatch, OUTREACH)
    monkeypatch.setattr(config, "OUTREACH_PROVIDER", "ses")
    monkeypatch.setattr(config, "AWS_ACCESS_KEY", "")
    monkeypatch.setattr(config, "AWS_SECRET_KEY", "")
    r = outreach_config.readiness()
    assert r["provider"] == "ses"
    assert any("AWS" in p for p in r["problems"])

    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "")
    r = outreach_config.readiness()
    assert any("OUTREACH_FROM_EMAIL" in p for p in r["problems"])


def test_readiness_refuses_a_reply_to_on_the_main_domain(monkeypatch):
    make_outreach_ready(monkeypatch, OUTREACH)
    monkeypatch.setattr(config, "OUTREACH_REPLY_TO", LEGACY_REPLIES)
    assert any("OUTREACH_REPLY_TO" in p for p in outreach_config.readiness()["problems"])


@pytest.mark.real_send_guard
def test_unpause_blocked_until_ready(fresh_db, monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", OUTREACH)
    monkeypatch.setattr(config, "OUTREACH_SMTP_PASSWORD", "")
    monkeypatch.setattr(config, "OUTREACH_IMAP_PASSWORD", "")
    with pytest.raises(SendRefused) as exc:
        send_guard.set_paused(False)
    assert exc.value.code == "outreach_not_ready"
    assert any("SMTP password" in p for p in exc.value.problems)
    assert len(exc.value.problems) == len(set(exc.value.problems))   # deduplicated
    assert send_guard.is_paused() is True


@pytest.mark.real_send_guard
def test_unpause_allowed_once_ready(fresh_db, ready):
    assert send_guard.unpause_blockers() == []
    send_guard.set_paused(False)
    assert send_guard.is_paused() is False
    send_guard.check(OUTREACH, "x@y.com")   # passes


@pytest.mark.real_send_guard
def test_unpause_refused_when_the_live_sender_is_not_the_outreach_address(fresh_db, ready):
    blockers = send_guard.unpause_blockers(live_from=MAIN)
    assert any("restart" in b.lower() for b in blockers)
    with pytest.raises(SendRefused):
        send_guard.set_paused(False, live_from=MAIN)
    assert send_guard.is_paused() is True
    assert send_guard.unpause_blockers(live_from=f"{NAME} <{OUTREACH.upper()}>") == []
    send_guard.set_paused(False, live_from=OUTREACH)
    assert send_guard.is_paused() is False


@pytest.mark.real_send_guard
def test_guard_refuses_legacy_sender_when_outreach_required(fresh_db, ready):
    send_guard.set_paused(False)
    with pytest.raises(SendRefused) as exc:
        send_guard.check(MAIN, "x@y.com")
    assert exc.value.code == "main_domain_sender"
    with pytest.raises(SendRefused) as exc:
        send_guard.check("other@elsewhere.com", "x@y.com")
    assert exc.value.code == "outreach_sender_missing"


# ---- test connection -----------------------------------------------------------

def test_test_connection_never_sends(ready):
    smtp_conns, imap_conns = [], []

    def smtp_factory(*a, **k):
        conn = FakeSMTP(*a, **k)
        smtp_conns.append(conn)
        return conn

    def imap_factory(*a, **k):
        conn = FakeIMAPConn(*a, **k)
        imap_conns.append(conn)
        return conn

    result = outreach_config.test_connection(smtp_factory=smtp_factory, imap_factory=imap_factory)
    assert result["smtp"] == "ok" and result["imap"] == "ok"
    smtp_calls = smtp_conns[0].calls
    assert "starttls" in smtp_calls and ("login", OUTREACH, "smtp-secret") in smtp_calls
    assert not any(c == "sendmail" or (isinstance(c, tuple) and c[0] == "send_message") for c in smtp_calls)
    imap_calls = [c[0] if isinstance(c, tuple) else c for c in imap_conns[0].calls]
    assert set(imap_calls) <= {"login", "select", "logout"}
    assert "login" in imap_calls and "select" in imap_calls
    assert ("select", "INBOX", True) in imap_conns[0].calls
    assert "smtp-secret" not in repr(result) and "imap-secret" not in repr(result)


def test_test_connection_reports_errors_without_secrets(ready):
    def smtp_factory(*a, **k):
        raise OSError("connection refused smtp-secret")

    def imap_factory(*a, **k):
        raise OSError("imap down")

    result = outreach_config.test_connection(smtp_factory=smtp_factory, imap_factory=imap_factory)
    assert result["smtp"].startswith("error: ") and result["imap"].startswith("error: ")
    assert "smtp-secret" not in repr(result)


def test_test_connection_does_not_connect_when_not_configured(monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "")
    touched = []
    result = outreach_config.test_connection(
        smtp_factory=lambda *a, **k: touched.append("smtp"),
        imap_factory=lambda *a, **k: touched.append("imap"),
    )
    assert touched == []
    assert result["smtp"].startswith("error: ") and result["imap"].startswith("error: ")


def test_test_connection_route(ready, monkeypatch, fresh_db):
    from import_test_support import client_with_key
    seen = {}

    def fake_test_connection():
        seen["called"] = True
        return {"provider": "smtp", "smtp": "ok", "imap": "error: nope"}
    monkeypatch.setattr(outreach_config, "test_connection", fake_test_connection)
    client = client_with_key(monkeypatch)
    r = client.post("/api/sending/test-connection")
    assert r.status_code == 200, r.text
    assert r.json()["smtp"] == "ok" and r.json()["imap"] == "error: nope"
    assert seen["called"]
    r = client.post("/api/sending/test-connection", headers={"X-API-Key": "wrong"})
    assert r.status_code in (401, 403)


# ---- reply checking across both mailboxes --------------------------------------

def _raw(**headers) -> bytes:
    return ("\r\n".join(f"{k}: {v}" for k, v in headers.items()) + "\r\n\r\n").encode("utf-8")


class _Mailbox:
    """A fake IMAP4_SSL connection serving a fixed list of raw header blocks."""

    def __init__(self, messages):
        self.messages = messages

    def login(self, user, password):
        pass

    def select(self, mailbox, readonly=False):
        return ("OK", [b""])

    def search(self, charset, criteria):
        return ("OK", [b" ".join(str(i).encode() for i in range(1, len(self.messages) + 1))])

    def fetch(self, number, command):
        return ("OK", [(b"1 (BODY[HEADER]", self.messages[int(number) - 1]), b")"])

    def logout(self):
        pass


@pytest.fixture
def two_mailboxes(monkeypatch, fresh_db, ready):
    import imaplib
    from emailer import reply_checker
    monkeypatch.setattr(config, "OUTREACH_IMAP_HOST", "imap.outreach-host.com")
    monkeypatch.setattr(config, "IMAP_HOST", "imap.legacy-host.com")
    monkeypatch.setattr(config, "IMAP_USER", LEGACY_REPLIES)
    monkeypatch.setattr(config, "IMAP_PASSWORD", "legacy-secret")
    monkeypatch.setattr(reply_checker, "_mark_replied_in_sheet", lambda *a, **k: None)
    monkeypatch.setattr(reply_checker, "_handle_reply_unsubscribe", lambda *a, **k: None)
    boxes = {"imap.outreach-host.com": [], "imap.legacy-host.com": []}
    opened = []

    def factory(host, port=993, **kw):
        opened.append(host)
        if boxes[host] is None:
            raise OSError(f"{host} unreachable")
        return _Mailbox(boxes[host])
    monkeypatch.setattr(imaplib, "IMAP4_SSL", factory)
    return boxes, opened


def test_mailboxes_lists_outreach_first_then_legacy(two_mailboxes):
    from emailer import reply_checker
    boxes = reply_checker._mailboxes()
    assert [b["label"] for b in boxes] == ["outreach", "legacy"]
    assert boxes[0]["host"] == "imap.outreach-host.com" and boxes[0]["user"] == OUTREACH
    assert boxes[1]["user"] == LEGACY_REPLIES


def test_reply_checker_scans_both_mailboxes_and_survives_one_failure(two_mailboxes):
    from emailer import reply_checker
    from storage import db
    boxes, opened = two_mailboxes
    db.log_email("Shop", "shop-example.com", "lead@shop-example.com", OUTREACH, "S", "B",
                 message_id="<sent@outreach-example.com>")
    boxes["imap.outreach-host.com"] = [_raw(**{
        "Message-ID": "<reply@shop-example.com>", "In-Reply-To": "<sent@outreach-example.com>",
        "From": "Lead <lead@shop-example.com>", "Subject": "Re: S",
    })]
    boxes["imap.legacy-host.com"] = None   # raises on connect
    summary = reply_checker.check_replies()
    assert opened == ["imap.outreach-host.com", "imap.legacy-host.com"]
    assert summary["replies"] == 1
    assert summary["mailboxes"]["outreach"] == "ok"
    assert summary["mailboxes"]["legacy"].startswith("error: ")
    assert "legacy-secret" not in repr(summary)
    assert db.get_email_history()[0]["replied"] is True


def test_reply_checker_raises_when_every_mailbox_fails(two_mailboxes):
    from emailer import reply_checker
    boxes, _ = two_mailboxes
    boxes["imap.outreach-host.com"] = None
    boxes["imap.legacy-host.com"] = None
    with pytest.raises(Exception, match="unreachable"):
        reply_checker.check_replies()


def test_own_outreach_addresses_are_never_replies(two_mailboxes, monkeypatch):
    from emailer import reply_checker
    from storage import db
    boxes, _ = two_mailboxes
    monkeypatch.setattr(config, "OUTREACH_REPLY_TO", "replies@outreach-example.com")
    # a test send to our own outreach addresses, then our own copies in the inbox
    db.log_email("Self", "outreach-example.com", OUTREACH, OUTREACH, "S", "B", message_id="<s1@x>")
    db.log_email("Self", "outreach-example.com", "replies@outreach-example.com", OUTREACH, "S", "B",
                 message_id="<s2@x>")
    boxes["imap.outreach-host.com"] = [
        _raw(**{"Message-ID": "<c1@x>", "From": f"{NAME} <{OUTREACH}>", "Subject": "S"}),
        _raw(**{"Message-ID": "<c2@x>", "From": "replies@outreach-example.com", "Subject": "S"}),
    ]
    summary = reply_checker.check_replies()
    assert summary["replies"] == 0
    assert all(not row["replied"] for row in db.get_email_history())


# ---- the real sender address is logged -------------------------------------------

def test_log_email_uses_real_sender_address():
    for rel in ("app.py", "main.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        calls = [m.start() for m in re.finditer(r"db\.log_email\s*,", src)]
        assert calls, rel
        for at in calls:
            args = src[at:src.index(")", at)]
            assert "config.FROM_EMAIL" not in args, f"{rel}: {args}"


def test_banner_has_a_test_connection_button():
    src = (ROOT / "frontend" / "src" / "SendingBanner.jsx").read_text(encoding="utf-8")
    assert "/api/sending/test-connection" in src
    assert "Test connection" in src
