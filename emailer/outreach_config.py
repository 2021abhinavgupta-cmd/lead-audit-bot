"""
The outreach mailbox: who cold mail is sent as, whether that is fully set up,
and the one place a sender for it is built.

Everything comes from env vars (config.OUTREACH_*). identity() and readiness()
never include a password, so their output is safe to show in the UI or return
from the API; test_connection() logs in to SMTP and IMAP and sends nothing.

Defaults that depend on another value are applied here, at call time, so a
test (or a runtime override) that changes OUTREACH_FROM_EMAIL also moves the
Reply-To and the SMTP/IMAP logins with it:
  Reply-To        -> the From address
  SMTP / IMAP user -> the From address
  IMAP password   -> the SMTP password (one Workspace App Password works for both)
"""

import imaplib
import smtplib

import config
from emailer import send_guard

IMAP_PORT = 993
TIMEOUT_SECONDS = 20
PROVIDERS = ("smtp", "ses")


def _from_email() -> str:
    return (config.OUTREACH_FROM_EMAIL or "").strip()


def _provider() -> str:
    return (getattr(config, "OUTREACH_PROVIDER", "") or "smtp").strip().lower()


def _smtp_password() -> str:
    return getattr(config, "OUTREACH_SMTP_PASSWORD", "") or ""


def _imap_password() -> str:
    return (getattr(config, "OUTREACH_IMAP_PASSWORD", "") or "") or _smtp_password()


def identity() -> dict:
    """The resolved outreach identity, without any secret."""
    from_email = _from_email()
    return {
        "provider": _provider(),
        "from_email": from_email,
        "from_name": (getattr(config, "OUTREACH_FROM_NAME", "") or "").strip(),
        "reply_to": (getattr(config, "OUTREACH_REPLY_TO", "") or "").strip() or from_email,
        "domain": send_guard.domain_of(from_email),
        "smtp_host": (getattr(config, "OUTREACH_SMTP_HOST", "") or "").strip(),
        "smtp_port": getattr(config, "OUTREACH_SMTP_PORT", 587) or 587,
        "smtp_user": (getattr(config, "OUTREACH_SMTP_USER", "") or "").strip() or from_email,
        "smtp_password_set": bool(_smtp_password()),
        "imap_host": (getattr(config, "OUTREACH_IMAP_HOST", "") or "").strip(),
        "imap_user": (getattr(config, "OUTREACH_IMAP_USER", "") or "").strip() or from_email,
        "imap_password_set": bool(_imap_password()),
    }


def imap_settings() -> dict | None:
    """Host / user / password of the outreach IMAP mailbox, or None when any
    piece is missing. Internal use only (contains the password)."""
    ident = identity()
    password = _imap_password()
    if not (ident["imap_host"] and ident["imap_user"] and password):
        return None
    return {"host": ident["imap_host"], "user": ident["imap_user"], "password": password}


def _sender_problems(ident: dict) -> list[str]:
    provider = ident["provider"]
    if provider not in PROVIDERS:
        return [f"OUTREACH_PROVIDER is '{provider}'; it must be 'smtp' or 'ses'."]
    if provider == "ses":
        if not (config.AWS_ACCESS_KEY and config.AWS_SECRET_KEY):
            return [
                "The outreach sender uses SES but the AWS keys are not set "
                "(AWS_ACCESS_KEY and AWS_SECRET_KEY), and the outreach domain must be verified in SES."
            ]
        return []
    missing = []
    if not ident["smtp_host"]:
        missing.append("SMTP host (OUTREACH_SMTP_HOST)")
    if not ident["smtp_user"]:
        missing.append("SMTP user (OUTREACH_SMTP_USER)")
    if not ident["smtp_password_set"]:
        missing.append("SMTP password (OUTREACH_SMTP_PASSWORD, an App Password for Google Workspace)")
    if missing:
        return ["The outreach mailbox cannot send yet: set the " + ", the ".join(missing) + "."]
    return []


def readiness() -> dict:
    """Is the outreach sender fully set up? Every missing piece is listed."""
    ident = identity()
    problems = list(send_guard.identity_problems())
    if ident["from_email"] and ident["domain"] and not send_guard.is_main_domain(ident["domain"]):
        reply_domain = send_guard.domain_of(ident["reply_to"])
        if not reply_domain:
            problems.append(f"OUTREACH_REPLY_TO ({ident['reply_to']}) is not a valid email address.")
        elif send_guard.is_main_domain(reply_domain):
            problems.append(
                f"OUTREACH_REPLY_TO ({ident['reply_to']}) is on the main domain ({reply_domain}); "
                "replies to cold outreach must go to the outreach mailbox."
            )
    problems.extend(_sender_problems(ident))
    imap_configured = imap_settings() is not None
    if not imap_configured:
        missing = [label for label, ok in (
            ("OUTREACH_IMAP_HOST", ident["imap_host"]),
            ("OUTREACH_IMAP_USER", ident["imap_user"]),
            ("OUTREACH_IMAP_PASSWORD", ident["imap_password_set"]),
        ) if not ok]
        problems.append(
            "IMAP for the outreach mailbox is not configured, so replies would not be tracked: set "
            + ", ".join(missing) + "."
        )
    return {
        "ready": not problems,
        "problems": problems,
        "from_email": ident["from_email"],
        "domain": ident["domain"],
        "provider": ident["provider"],
        "imap_configured": imap_configured,
    }


def build_sender():
    """The outreach sender: SESSender for provider 'ses', SMTPSender otherwise."""
    ident = identity()
    kwargs = {"from_name": ident["from_name"], "reply_to": ident["reply_to"]}
    if ident["provider"] == "ses":
        from emailer.ses_sender import SESSender
        return SESSender(from_email=ident["from_email"], **kwargs)
    if ident["provider"] != "smtp":
        print(f"[Outreach] Unknown OUTREACH_PROVIDER '{ident['provider']}'; using SMTP.")
    from emailer.smtp_sender import SMTPSender
    return SMTPSender(
        host=ident["smtp_host"], port=ident["smtp_port"], user=ident["smtp_user"],
        password=_smtp_password(), from_email=ident["from_email"], **kwargs,
    )


def _error(e: Exception, *secrets: str) -> str:
    text = f"{type(e).__name__}: {e}" if not str(e) else str(e)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return "error: " + text[:300]


def _test_smtp(ident: dict, smtp_factory) -> str:
    if ident["provider"] == "ses":
        # SES has no SMTP login here; ask the API for the quota instead.
        try:
            build_sender().client.get_send_quota()
            return "ok"
        except Exception as e:
            return _error(e, config.AWS_SECRET_KEY or "")
    problems = _sender_problems(ident)
    if not ident["from_email"]:
        problems = ["OUTREACH_FROM_EMAIL is not set."] + problems
    if problems:
        return "error: not configured. " + " ".join(problems)
    password = _smtp_password()
    try:
        with smtp_factory(ident["smtp_host"], int(ident["smtp_port"]), timeout=TIMEOUT_SECONDS) as server:
            server.starttls()
            server.login(ident["smtp_user"], password)
        return "ok"
    except Exception as e:
        return _error(e, password)


def _test_imap(imap_factory) -> str:
    settings = imap_settings()
    if settings is None or not _from_email():
        return "error: not configured. Set OUTREACH_FROM_EMAIL and the OUTREACH_IMAP_* settings."
    connection = None
    try:
        connection = imap_factory(settings["host"], IMAP_PORT, timeout=TIMEOUT_SECONDS)
        connection.login(settings["user"], settings["password"])
        status, _ = connection.select("INBOX", readonly=True)
        if status != "OK":
            return f"error: could not open INBOX ({status})"
        return "ok"
    except Exception as e:
        return _error(e, settings["password"])
    finally:
        if connection is not None:
            try:
                connection.logout()
            except Exception:
                pass


def test_connection(smtp_factory=None, imap_factory=None) -> dict:
    """Log in to the outreach SMTP (or check SES) and IMAP. Sends nothing,
    reads nothing (INBOX is opened read only and never searched)."""
    smtp_factory = smtp_factory or smtplib.SMTP
    imap_factory = imap_factory or imaplib.IMAP4_SSL
    ident = identity()
    return {
        "provider": ident["provider"],
        "from_email": ident["from_email"],
        "smtp": _test_smtp(ident, smtp_factory),
        "imap": _test_imap(imap_factory),
    }
