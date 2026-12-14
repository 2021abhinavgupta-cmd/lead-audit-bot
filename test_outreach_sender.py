"""Outreach sender identity (Task 2 of the outreach rework).

The outreach mailbox (SMTP or SES, its own From / Reply-To / IMAP) becomes the
only sender the app uses, and sending cannot resume until it is fully set up.
No network: smtplib / imaplib / boto are replaced with recording fakes.
Every address here is a placeholder: the "main" domain is configured as
main-example.com for these tests, standing in for the agency's real domain.
"""
import ast
import re
import smtplib
import socket
import ssl
from datetime import datetime, timedelta, timezone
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
    """Records every call. `script` maps a phase ("starttls", "login",
    "before_data", "data", "after_data", "quit") to an exception raised there,
    on the first connection only unless script["always"] is set.
    send_message goes through self.data(), like smtplib's sendmail does."""

    instances = []
    script = {}

    def __init__(self, host, port, timeout=None, context=None, **kw):
        self.host, self.port, self.timeout = host, port, timeout
        self.context = context
        self.tls_context = None
        self.calls = []
        FakeSMTP.instances.append(self)

    def _maybe(self, phase):
        exc = FakeSMTP.script.get(phase)
        if exc is not None and (len(FakeSMTP.instances) == 1 or FakeSMTP.script.get("always")):
            raise exc

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.quit()
        return False

    def ehlo(self, *a):
        self.calls.append("ehlo")

    def starttls(self, *a, context=None, **k):
        self.calls.append("starttls")
        self.tls_context = context
        self._maybe("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))
        self._maybe("login")

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.calls.append(("send_message", from_addr, to_addrs))
        self._maybe("before_data")
        self.data(b"message")
        self._maybe("after_data")
        return dict(FakeSMTP.script.get("refused", {}))

    def data(self, payload):
        self.calls.append("data")
        self._maybe("data")
        return (250, b"OK")

    def sendmail(self, *a, **k):
        self.calls.append("sendmail")

    def quit(self):
        self.calls.append("quit")
        self._maybe("quit")

    def close(self):
        self.calls.append("close")


class FakeIMAPConn:
    def __init__(self, host, port=993, **kw):
        self.host = host
        self.kw = kw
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
    FakeSMTP.script = {}
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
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
    fake_smtp.script = {"before_data": smtplib.SMTPResponseException(421, b"Try again later")}
    message_id = get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert message_id
    assert len(fake_smtp.instances) == 2, "a 4xx before DATA gets exactly one retry"
    first = fake_smtp.instances[0]
    assert (first.host, first.port) == ("smtp.example-host.com", 2525)
    assert first.calls.index("starttls") < first.calls.index(("login", OUTREACH, "smtp-secret"))
    sends = [c for c in fake_smtp.instances[1].calls if isinstance(c, tuple) and c[0] == "send_message"]
    assert sends == [("send_message", OUTREACH, ["lead@shop-example.com"])]


def test_smtp_sender_5xx_and_bad_login_are_not_retried(ready, fake_smtp, monkeypatch):
    fake_smtp.script = {"before_data": smtplib.SMTPResponseException(550, b"Rejected")}
    with pytest.raises(Exception, match="550"):
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 1

    fake_smtp.instances.clear()
    fake_smtp.script = {"login": smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")}
    with pytest.raises(Exception) as exc:
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert "OUTREACH_SMTP_PASSWORD" in str(exc.value)
    assert "smtp-secret" not in str(exc.value)
    assert len(fake_smtp.instances) == 1


def _is_verifying(ctx) -> bool:
    return isinstance(ctx, ssl.SSLContext) and ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED


def test_smtp_sender_verifies_the_server_certificate(ready, fake_smtp):
    get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert _is_verifying(fake_smtp.instances[0].tls_context)


def test_port_465_uses_implicit_tls_with_a_verifying_context(ready, fake_smtp, monkeypatch):
    ssl_conns = []

    class FakeSSL(FakeSMTP):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            ssl_conns.append(self)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSSL)
    monkeypatch.setattr(config, "OUTREACH_SMTP_PORT", 465)
    assert get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(ssl_conns) == 1 and ssl_conns[0].port == 465
    assert _is_verifying(ssl_conns[0].context)
    assert "starttls" not in ssl_conns[0].calls


def test_legacy_gmail_sender_verifies_the_certificate_too(fake_smtp, monkeypatch):
    from emailer.gmail_sender import GmailSender
    monkeypatch.setattr(config, "GMAIL_USER", OUTREACH)
    monkeypatch.setattr(config, "GMAIL_APP_PASSWORD", "gmail-secret")
    GmailSender().send_email("lead@shop-example.com", "Subj", "Body")
    assert _is_verifying(fake_smtp.instances[0].tls_context)


def test_a_quit_failure_after_a_successful_send_is_not_retried(ready, fake_smtp):
    fake_smtp.script = {"quit": smtplib.SMTPResponseException(421, b"closing")}
    assert get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 1, "the message was accepted; a retry would send it twice"


@pytest.mark.parametrize("exc", [socket.timeout("timed out"), smtplib.SMTPServerDisconnected("gone"),
                                 ConnectionResetError("reset")])
@pytest.mark.parametrize("phase", ["data", "after_data"])
def test_a_drop_during_or_after_data_is_not_retried(ready, fake_smtp, exc, phase):
    fake_smtp.script = {phase: exc}
    with pytest.raises(Exception) as raised:
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 1
    assert "delivery unknown" in str(raised.value).lower()
    assert "sent folder" in str(raised.value).lower()


def test_a_drop_before_data_is_retried(ready, fake_smtp):
    fake_smtp.script = {"before_data": smtplib.SMTPServerDisconnected("gone")}
    assert get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 2


def test_an_explicit_4xx_reply_to_data_is_retried_and_5xx_is_not(ready, fake_smtp):
    fake_smtp.script = {"data": smtplib.SMTPDataError(451, b"try later")}
    assert get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 2

    fake_smtp.instances.clear()
    fake_smtp.script = {"data": smtplib.SMTPDataError(554, b"rejected")}
    with pytest.raises(Exception, match="554"):
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 1


@pytest.mark.parametrize("exc", [smtplib.SMTPNotSupportedError("STARTTLS extension not supported"),
                                 ssl.SSLCertVerificationError("certificate verify failed"),
                                 ssl.SSLError("bad record")])
def test_tls_failures_are_permanent(ready, fake_smtp, exc):
    fake_smtp.script = {"starttls": exc}
    with pytest.raises(Exception):
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert len(fake_smtp.instances) == 1


def test_refused_recipients_are_logged(ready, fake_smtp, capsys):
    fake_smtp.script = {"refused": {"other@shop-example.com": (550, b"no such user")}}
    assert get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert "other@shop-example.com" in capsys.readouterr().out


def test_a_refused_primary_recipient_is_a_permanent_error(ready, fake_smtp):
    fake_smtp.script = {"refused": {"Lead@Shop-Example.com": (550, b"no such user")}}
    with pytest.raises(Exception, match="refused the recipient") as raised:
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert "delivery unknown" not in str(raised.value).lower()
    assert len(fake_smtp.instances) == 1, "never retried"


@pytest.mark.parametrize("phase,exc", [
    ("login", smtplib.SMTPAuthenticationError(535, b"bad credentials")),
    ("starttls", ssl.SSLCertVerificationError("certificate verify failed")),
    ("starttls", smtplib.SMTPNotSupportedError("STARTTLS extension not supported")),
    ("before_data", smtplib.SMTPSenderRefused(553, b"not allowed", OUTREACH)),
    ("before_data", smtplib.SMTPRecipientsRefused({"lead@shop-example.com": (550, b"no such user")})),
    ("before_data", smtplib.SMTPResponseException(554, b"policy")),
])
def test_definite_non_deliveries_are_not_delivered_errors(ready, fake_smtp, phase, exc):
    from emailer.smtp_sender import NotDeliveredError
    fake_smtp.script = {phase: exc}
    with pytest.raises(NotDeliveredError):
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")


@pytest.mark.parametrize("phase,exc", [
    ("data", smtplib.SMTPDataError(554, b"rejected")),        # a reply to DATA: not on the definite list
    ("after_data", socket.timeout("timed out")),               # delivery unknown
])
def test_failures_once_data_started_are_not_marked_not_delivered(ready, fake_smtp, phase, exc):
    from emailer.smtp_sender import NotDeliveredError
    fake_smtp.script = {phase: exc}
    with pytest.raises(Exception) as raised:
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert not isinstance(raised.value, NotDeliveredError)


def test_a_refused_primary_recipient_is_a_not_delivered_error(ready, fake_smtp):
    from emailer.smtp_sender import NotDeliveredError
    fake_smtp.script = {"refused": {"lead@shop-example.com": (550, b"no such user")}}
    with pytest.raises(NotDeliveredError):
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")


def test_a_delivery_unknown_error_carries_the_message_id_it_was_sent_with(ready, fake_smtp):
    fake_smtp.script = {"after_data": socket.timeout("timed out")}
    with pytest.raises(Exception) as raised:
        get_sender().send_email("lead@shop-example.com", "Subj", "Body")
    assert re.fullmatch(r"<[^>]+@outreach-example\.com>", raised.value.message_id)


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
    assert _is_verifying(smtp_conns[0].tls_context)
    assert _is_verifying(imap_conns[0].kw.get("ssl_context"))
    assert imap_conns[0].kw.get("timeout")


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
    """A fake IMAP4_SSL connection serving a fixed list of messages: each is a
    raw header block, or (header block, body bytes) for the body fetch."""

    def __init__(self, messages):
        self.messages = messages

    def login(self, user, password):
        pass

    def select(self, mailbox, readonly=False):
        return ("OK", [b""])

    def search(self, charset, criteria):
        return ("OK", [b" ".join(str(i).encode() for i in range(1, len(self.messages) + 1))])

    def fetch(self, number, command):
        item = self.messages[int(number) - 1]
        headers, body = item if isinstance(item, tuple) else (item, b"")
        if "TEXT" in command:
            return ("OK", [(f"{int(number)} (BODY[TEXT]".encode(), body), b")"])
        return ("OK", [(f"{int(number)} (BODY[HEADER]".encode(), headers), b")"])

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


def test_smtp_and_imap_logins_are_own_addresses(two_mailboxes, monkeypatch):
    from emailer import reply_checker
    from storage import db
    boxes, _ = two_mailboxes
    monkeypatch.setattr(config, "OUTREACH_SMTP_USER", "smtp-login@outreach-example.com")
    monkeypatch.setattr(config, "OUTREACH_IMAP_USER", "imap-login@outreach-example.com")
    for i, address in enumerate(("smtp-login@outreach-example.com", "imap-login@outreach-example.com")):
        db.log_email("Self", "outreach-example.com", address, OUTREACH, "S", "B", message_id=f"<own{i}@x>")
    boxes["imap.outreach-host.com"] = [
        _raw(**{"Message-ID": "<o1@x>", "From": "smtp-login@outreach-example.com", "Subject": "S"}),
        _raw(**{"Message-ID": "<o2@x>", "From": "imap-login@outreach-example.com", "Subject": "S"}),
    ]
    assert reply_checker.check_replies()["replies"] == 0


def test_imap_uses_a_verifying_tls_context_and_a_timeout(fresh_db, ready, monkeypatch):
    import imaplib
    from emailer import reply_checker
    seen = []

    def factory(host, port=993, **kw):
        seen.append(kw)
        return _Mailbox([])
    monkeypatch.setattr(imaplib, "IMAP4_SSL", factory)
    reply_checker.check_replies()
    assert seen and _is_verifying(seen[0].get("ssl_context"))
    assert seen[0].get("timeout") == reply_checker.IMAP_TIMEOUT_SECONDS == 30


def test_the_same_reply_in_both_mailboxes_is_recorded_once(two_mailboxes):
    from emailer import reply_checker
    from storage import db
    boxes, _ = two_mailboxes
    db.log_email("Shop", "shop-example.com", "lead@shop-example.com", OUTREACH, "S", "B",
                 message_id="<sent@outreach-example.com>")
    headers = _raw(**{"Message-ID": "<dup@shop-example.com>", "In-Reply-To": "<sent@outreach-example.com>",
                      "From": "lead@shop-example.com", "Subject": "Re: S"})
    boxes["imap.outreach-host.com"] = [(headers, b"Yes, this is great, I love it. Let's talk!")]
    boxes["imap.legacy-host.com"] = [(headers, b"")]
    summary = reply_checker.check_replies()
    assert summary["replies"] == 1
    replies = db.get_replies()
    assert len(replies) == 1 and replies[0]["sentiment"] == "positive"


# ---- follow-ups only after a fresh reply scan --------------------------------------

def test_a_successful_scan_records_its_time_per_mailbox(two_mailboxes):
    from emailer import reply_checker
    boxes, _ = two_mailboxes
    boxes["imap.legacy-host.com"] = None
    reply_checker.check_replies()
    assert reply_checker.last_scan_at("outreach") is not None
    assert reply_checker.last_scan_at("legacy") is None, "a failed mailbox must not look scanned"
    assert reply_checker.outreach_replies_fresh(max_age_hours=6) is True


def test_outreach_replies_are_stale_after_a_failed_or_old_scan(two_mailboxes):
    from emailer import reply_checker
    from storage import db
    boxes, _ = two_mailboxes
    assert reply_checker.outreach_replies_fresh() is False          # never scanned
    boxes["imap.outreach-host.com"] = None
    reply_checker.check_replies()                                    # legacy ok, outreach failed
    assert reply_checker.outreach_replies_fresh() is False
    old = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    db.set_setting(reply_checker.SCAN_KEY_PREFIX + "outreach", old)
    assert reply_checker.outreach_replies_fresh(max_age_hours=6) is False
    assert reply_checker.outreach_replies_fresh(max_age_hours=8) is True


def test_replies_count_as_fresh_when_no_outreach_mailbox_is_configured(fresh_db, monkeypatch):
    from emailer import reply_checker
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "")
    assert reply_checker.outreach_replies_fresh() is True


class _Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def record(*a, **k):
            self.calls.append(name)
            return []
        return record


# ---- readiness survives restarts -------------------------------------------------

class _Recording(BaseSender):
    provider_name = "recording"

    def __init__(self, from_email=OUTREACH, **kw):
        super().__init__(from_email=from_email, **kw)
        self.transport_calls = []

    def _transport_send(self, msg, to_email):
        self.transport_calls.append(to_email)

    def check_quota(self):
        return {"Max24HourSend": 1, "SentLast24Hours": 0, "Remaining": 1}


@pytest.mark.real_send_guard
def test_guard_refuses_a_main_domain_reply_to(fresh_db, ready, monkeypatch):
    monkeypatch.setattr("emailer.base_sender.db.is_suppressed", lambda email: False)
    send_guard.set_paused(False)
    with pytest.raises(SendRefused) as exc:
        send_guard.check(OUTREACH, "x@y.com", reply_to=LEGACY_REPLIES)
    assert exc.value.code == "main_domain_sender"
    send_guard.check(OUTREACH, "x@y.com", reply_to=OUTREACH)    # passes

    sender = _Recording(reply_to=LEGACY_REPLIES)
    with pytest.raises(SendRefused):
        sender.send_email("x@y.com", "S", "B")
    assert sender.send_followup("x@y.com", "S", "B") is False
    assert sender.transport_calls == []
    assert _Recording(reply_to=OUTREACH).send_email("x@y.com", "S", "B")


@pytest.mark.real_send_guard
def test_startup_pauses_sending_when_readiness_fails(fresh_db, ready, monkeypatch, capsys):
    send_guard.set_paused(False)
    assert send_guard.pause_if_not_ready(live_from=OUTREACH) == []
    assert send_guard.is_paused() is False

    monkeypatch.setattr(config, "OUTREACH_IMAP_PASSWORD", "")
    monkeypatch.setattr(config, "OUTREACH_SMTP_PASSWORD", "")
    problems = send_guard.pause_if_not_ready(live_from=OUTREACH)
    assert problems and send_guard.is_paused() is True
    assert "paused" in capsys.readouterr().out.lower()


@pytest.mark.real_send_guard
def test_startup_pauses_when_the_live_sender_is_wrong(fresh_db, ready):
    send_guard.set_paused(False)
    assert send_guard.pause_if_not_ready(live_from=MAIN)
    assert send_guard.is_paused() is True


@pytest.mark.real_send_guard
def test_startup_leaves_a_paused_app_paused(fresh_db, ready):
    assert send_guard.pause_if_not_ready(live_from=OUTREACH) == []
    assert send_guard.is_paused() is True


def test_app_startup_runs_the_readiness_check(fresh_db, monkeypatch):
    from fastapi.testclient import TestClient
    import app as app_module
    calls = []
    monkeypatch.setattr(send_guard, "pause_if_not_ready", lambda live_from=None: calls.append(live_from) or [])
    with TestClient(app_module.app):
        pass
    assert calls == [app_module._sender_address(app_module.ses)]


def test_scheduler_start_runs_the_readiness_check(monkeypatch):
    import inspect
    import main as main_module
    import scheduler
    calls = []
    monkeypatch.setattr(send_guard, "pause_if_not_ready", lambda live_from=None: calls.append(live_from) or [])
    scheduler._enforce_send_readiness()
    assert calls == [getattr(main_module.ses, "from_email", "") or ""]
    src = inspect.getsource(scheduler.start_scheduler)
    assert src.index("_enforce_send_readiness()") < src.index("add_job")


# ---- header input validation -------------------------------------------------------

@pytest.mark.parametrize("name", ["Alex\r\nBcc: x@evil.com", "Alex <x@evil.com>", "alex@evil.com", "Alex\nSender"])
def test_readiness_refuses_an_unsafe_display_name(monkeypatch, name):
    make_outreach_ready(monkeypatch, OUTREACH)
    monkeypatch.setattr(config, "OUTREACH_FROM_NAME", name)
    assert any("OUTREACH_FROM_NAME" in p for p in outreach_config.readiness()["problems"])
    sender = outreach_config.build_sender()
    header = sender._build_initial_message("lead@shop-example.com", "S", "B", "<m@x>")["From"]
    assert "\n" not in header and "\r" not in header and "evil" not in header


def test_readiness_refuses_a_display_name_style_from_address(monkeypatch):
    make_outreach_ready(monkeypatch, f"{NAME} <{OUTREACH}>")
    problems = outreach_config.readiness()["problems"]
    assert any("bare address" in p for p in problems)
    assert outreach_config.build_sender().from_email == OUTREACH    # envelope gets the bare address


@pytest.mark.parametrize("address", [f"{OUTREACH}\r\nBcc: x@evil.com", "two@a.com, three@b.com", "no-at-sign"])
def test_readiness_refuses_a_malformed_from_address(monkeypatch, address):
    make_outreach_ready(monkeypatch, address)
    assert not outreach_config.readiness()["ready"]


def test_a_lookalike_of_the_main_domain_is_rejected(monkeypatch):
    lookalike = "sender@main-exаmple.com"          # Cyrillic a
    make_outreach_ready(monkeypatch, lookalike)
    problems = outreach_config.readiness()["problems"]
    assert problems and any("ASCII" in p for p in problems)


def test_a_fullwidth_spelling_of_the_main_domain_is_the_main_domain():
    fullwidth = "owner@ｍａｉｎ-example.com"   # fullwidth "main"
    assert send_guard.domain_of(fullwidth) == MAIN_DOMAIN
    assert send_guard.is_main_domain(send_guard.domain_of(fullwidth)) is True


@pytest.mark.real_send_guard
def test_guard_refuses_a_lookalike_from(fresh_db, ready):
    send_guard.set_paused(False)
    with pytest.raises(SendRefused):
        send_guard.check("sender@outreach-exаmple.com", "x@y.com")


# ---- PDFs and the audit card show the live sender -------------------------------------

def test_reports_use_the_live_senders_reply_address():
    import app as app_module
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "config.REPLY_TO_EMAIL" not in src
    assert '"sender_email": config.FROM_EMAIL' not in src
    sender = BaseSender(OUTREACH, reply_to="replies@outreach-example.com")
    assert app_module._sender_reply_to(sender) == "replies@outreach-example.com"


# ---- the real sender address is logged -------------------------------------------

def _log_email_calls(tree):
    """Every db.log_email(...) call and every asyncio.to_thread(db.log_email, ...)
    call, as the list of its arguments after the function itself."""
    def is_log_email(node):
        return (isinstance(node, ast.Attribute) and node.attr == "log_email"
                and isinstance(node.value, ast.Name) and node.value.id == "db")

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if is_log_email(node.func):
            yield node.args, node.keywords
        elif node.args and is_log_email(node.args[0]):
            yield node.args[1:], node.keywords


def test_log_email_uses_real_sender_address():
    # main.py's only log_email call was in run_followups, deleted in the final
    # review; any it gains later must use the real sender too.
    for rel in ("app.py", "main.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        calls = list(_log_email_calls(tree))
        assert calls or rel == "main.py", rel
        for args, keywords in calls:
            assert len(args) >= 4, f"{rel}: {ast.unparse(args[0]) if args else ''}"
            sender_arg = ast.unparse(args[3])
            assert "FROM_EMAIL" not in sender_arg, f"{rel}: sender is {sender_arg}"
            everything = " ".join(ast.unparse(a) for a in args) + " ".join(ast.unparse(k.value) for k in keywords)
            assert "config.FROM_EMAIL" not in everything, rel


def test_banner_has_a_test_connection_button():
    src = (ROOT / "frontend" / "src" / "SendingBanner.jsx").read_text(encoding="utf-8")
    assert "/api/sending/test-connection" in src
    assert "Test connection" in src


def test_a_picture_free_first_email_has_no_agency_header_or_empty_footer_panel():
    from emailer.smtp_sender import SMTPSender
    nl = chr(10)
    sender = SMTPSender(host="smtp.example-host.com", port=587, user="o@outreach-x.example", password="",
                        from_email="o@outreach-x.example")
    msg = sender._build_initial_message("a@b.in", "Subject", "Hi there," + nl + nl + "Body.", "<id@x.example>")
    html = [p.get_payload(decode=True).decode() for p in msg.walk() if p.get_content_type() == "text/html"][0]
    # PDF-themed layout (owner, 2026-12-14): the deck colours, still no agency name and no footer panel.
    assert "MMGA" not in html and "Body." in html
    assert "#1542CC" in html and "#D8F564" in html and "<!--FOOTER-->" not in html
    plain = [p.get_payload(decode=True).decode() for p in msg.walk() if p.get_content_type() == "text/plain"][0]
    assert plain.startswith("Hi there,")
