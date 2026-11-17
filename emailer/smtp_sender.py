"""
SMTP Sender — delivers mail through any authenticated SMTP submission server
(Google Workspace, Zoho, a hosting provider's mailbox) on the outreach domain.

A host/port/user/password generalisation of GmailSender's transport: same
fresh-connection-per-send, STARTTLS before credentials, and the same error
mapping (4xx and dropped connections are TransientSendError, worth the one
retry BaseSender gives; a bad login, a refused sender or a 5xx is permanent).
GmailSender stays as it is, pinned by its own tests.

Credentials come from env vars only (emailer/outreach_config.py builds this);
no error message ever carries the password.
"""

import smtplib
import socket

import config
from storage import db
from emailer.base_sender import BaseSender, TransientSendError

SMTP_TIMEOUT_SECONDS = 30


class SMTPSender(BaseSender):
    """Send through an authenticated SMTP mailbox (STARTTLS)."""

    provider_name = "SMTP"

    def __init__(self, *, host: str, port: int, user: str, password: str, from_email: str,
                 from_name: str = "", reply_to: str = ""):
        super().__init__(from_email=from_email, from_name=from_name, reply_to=reply_to)
        self.host = (host or "").strip()
        self.port = int(port or 587)
        self.user = (user or "").strip()
        self._password = password or ""

        if not (self.host and self.user and self._password):
            print(
                "[SMTP] WARNING: the outreach SMTP host / user / password are not all set "
                "(OUTREACH_SMTP_HOST, OUTREACH_SMTP_USER, OUTREACH_SMTP_PASSWORD); every send will fail."
            )

    def __repr__(self) -> str:
        # Never let a debug print of the sender show the password.
        return f"<SMTPSender {self.from_email} via {self.host}:{self.port}>"

    def _transport_send(self, msg, to_email: str) -> None:
        if not (self.host and self.user and self._password):
            raise Exception(
                "SMTP transport is not configured: set OUTREACH_SMTP_HOST, "
                "OUTREACH_SMTP_USER and OUTREACH_SMTP_PASSWORD"
            )

        # A fresh connection per send: sends are minutes apart by design and
        # providers drop idle SMTP sessions.
        try:
            with smtplib.SMTP(self.host, self.port, timeout=SMTP_TIMEOUT_SECONDS) as server:
                server.starttls()
                server.login(self.user, self._password)
                server.send_message(
                    msg, from_addr=self.from_email,
                    to_addrs=self._envelope_recipients(to_email, msg),
                )

        except smtplib.SMTPAuthenticationError as e:
            # Retrying a bad credential just delays the same failure.
            raise Exception(
                f"{self.host} rejected the login for {self.user}: {e}. Check "
                "OUTREACH_SMTP_PASSWORD (for Google Workspace, an App Password with "
                "2-Step Verification on, not the account password)."
            ) from e

        except smtplib.SMTPSenderRefused as e:
            raise Exception(
                f"{self.host} refused the sender address {self.from_email}: {e}. It must be "
                "the authenticated mailbox or an alias it is allowed to send as."
            ) from e

        except smtplib.SMTPRecipientsRefused as e:
            raise Exception(f"{self.host} refused the recipient {to_email}: {e}") from e

        except smtplib.SMTPResponseException as e:
            # 4xx is a soft failure worth one retry; 5xx is permanent.
            if 400 <= e.smtp_code < 500:
                raise TransientSendError(f"SMTP temporary error {e.smtp_code}: {e.smtp_error}") from e
            raise Exception(f"SMTP error {e.smtp_code}: {e.smtp_error}") from e

        except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, socket.timeout, OSError) as e:
            raise TransientSendError(f"SMTP connection problem ({self.host}:{self.port}): {e}") from e

    def check_quota(self) -> dict:
        """
        Remaining daily capacity: DAILY_EMAIL_LIMIT against the rolling 24h
        send count in SQLite (SMTP has no quota API). The weekly cap is the
        send guard's job, not this.
        """
        cap = float(config.DAILY_EMAIL_LIMIT)
        try:
            sent = float(db.count_emails_sent_today())
        except Exception as e:
            print(f"[SMTP] Could not read today's send count: {e}")
            sent = 0.0
        return {
            "Max24HourSend": cap,
            "SentLast24Hours": sent,
            "Remaining": max(0.0, cap - sent),
        }
