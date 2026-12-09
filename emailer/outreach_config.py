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
import ssl

import config
from emailer import send_guard

IMAP_PORT = 993
TIMEOUT_SECONDS = 20
PROVIDERS = ("smtp", "ses")


def _from_email() -> str:
    # Always the bare address, so the envelope and Message-ID never carry a
    # display name even if one was put in the env var (readiness refuses it).
    return send_guard.bare_address(config.OUTREACH_FROM_EMAIL)


_UNSAFE_NAME_CHARS = set("\r\n<>@\"")


def _raw_from_name() -> str:
    return getattr(config, "OUTREACH_FROM_NAME", "") or ""


def _name_problem(name: str) -> str | None:
    if _UNSAFE_NAME_CHARS & set(name) or any(ord(c) < 32 for c in name):
        return (
            "OUTREACH_FROM_NAME must be a plain name, without line breaks, quotes, "
            "'<', '>' or '@'."
        )
    return None


def _from_name() -> str:
    """The display name, or "" when it is unsafe (readiness reports why)."""
    name = _raw_from_name().strip()
    return "" if _name_problem(name) else name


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
        "from_name": _from_name(),
        "reply_to": send_guard.bare_address(getattr(config, "OUTREACH_REPLY_TO", "")) or from_email,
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
    raw_reply_to = (getattr(config, "OUTREACH_REPLY_TO", "") or "").strip()
    if raw_reply_to:
        problems.extend(send_guard.address_problems(
            raw_reply_to, "OUTREACH_REPLY_TO",
            "replies to cold outreach must go to the outreach mailbox.",
        ))
    name_problem = _name_problem(_raw_from_name().strip())
    if name_problem:
        problems.append(name_problem)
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
    elif (ident["reply_to"] or "").strip().lower() != (ident["imap_user"] or "").strip().lower():
        # Replies land where Reply-To points; only OUTREACH_IMAP_USER is scanned.
        problems.append(
            f"Replies go to a mailbox that is not scanned: Reply-To is {ident['reply_to']} but the scanned "
            f"outreach mailbox (OUTREACH_IMAP_USER) is {ident['imap_user']}. Set OUTREACH_IMAP_USER to the "
            "Reply-To mailbox, or leave OUTREACH_REPLY_TO empty so replies come back to the From address."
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


def _test_smtp(ident: dict, smtp_factory, smtp_ssl_factory) -> str:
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
    port = int(ident["smtp_port"])
    server = None
    try:
        # Same verified TLS as SMTPSender: implicit on 465, STARTTLS otherwise.
        if port == 465:
            server = smtp_ssl_factory(ident["smtp_host"], port, timeout=TIMEOUT_SECONDS,
                                      context=ssl.create_default_context())
        else:
            server = smtp_factory(ident["smtp_host"], port, timeout=TIMEOUT_SECONDS)
            server.starttls(context=ssl.create_default_context())
        server.login(ident["smtp_user"], password)
        return "ok"
    except Exception as e:
        return _error(e, password)
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                try:
                    server.close()
                except Exception:
                    pass


def _test_imap(imap_factory) -> str:
    settings = imap_settings()
    if settings is None or not _from_email():
        return "error: not configured. Set OUTREACH_FROM_EMAIL and the OUTREACH_IMAP_* settings."
    connection = None
    try:
        connection = imap_factory(settings["host"], IMAP_PORT, ssl_context=ssl.create_default_context(),
                                  timeout=TIMEOUT_SECONDS)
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


def test_connection(smtp_factory=None, imap_factory=None, smtp_ssl_factory=None) -> dict:
    """Log in to the outreach SMTP (or check SES) and IMAP. Sends nothing,
    reads nothing (INBOX is opened read only and never searched). TLS is
    verified on both (certificate and host name)."""
    smtp_factory = smtp_factory or smtplib.SMTP
    smtp_ssl_factory = smtp_ssl_factory or smtplib.SMTP_SSL
    imap_factory = imap_factory or imaplib.IMAP4_SSL
    ident = identity()
    return {
        "provider": ident["provider"],
        "from_email": ident["from_email"],
        "smtp": _test_smtp(ident, smtp_factory, smtp_ssl_factory),
        "imap": _test_imap(imap_factory),
    }
