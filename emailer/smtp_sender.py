"""
SMTP Sender — delivers mail through any authenticated SMTP submission server
(Google Workspace, Zoho, a hosting provider's mailbox) on the outreach domain.

A host/port/user/password generalisation of GmailSender's transport: a fresh
connection per send, verified TLS (STARTTLS, or implicit TLS on port 465)
before credentials, and a retry only where it cannot send twice (see
_transport_send). GmailSender stays as it is, pinned by its own tests.

Credentials come from env vars only (emailer/outreach_config.py builds this);
no error message ever carries the password.
"""

import smtplib
import socket
import ssl

import config
from storage import db
from emailer.base_sender import BaseSender, TransientSendError

SMTP_TIMEOUT_SECONDS = 30


class DeliveryUnknownError(Exception):
    """The connection failed during or after DATA: the message may or may not
    have been delivered. Permanent on purpose: a retry could send it twice."""


class NotDeliveredError(Exception):
    """A permanent failure that certainly delivered nothing to the recipient:
    the login, TLS or configuration failed, or the server gave an explicit 5xx
    refusal before the message data. Safe to retry by hand without checking
    the Sent folder (outreach/runner.py relies on this)."""


class RecipientRefusedError(NotDeliveredError):
    """The server accepted the message for other envelope recipients but
    refused the primary recipient. Permanent: nothing reached the lead."""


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

    def _connect(self):
        """Connect, secure and log in. Port 465 is implicit TLS (SMTP_SSL);
        anything else is STARTTLS. Both verify the server certificate and host
        name: credentials never go to a server we cannot authenticate."""
        context = ssl.create_default_context()
        if self.port == 465:
            server = smtplib.SMTP_SSL(self.host, self.port, timeout=SMTP_TIMEOUT_SECONDS, context=context)
        else:
            server = smtplib.SMTP(self.host, self.port, timeout=SMTP_TIMEOUT_SECONDS)
            try:
                server.starttls(context=context)
            except BaseException:
                self._close(server)
                raise
        try:
            server.login(self.user, self._password)
        except BaseException:
            self._close(server)
            raise
        return server

    @staticmethod
    def _close(server) -> None:
        if server is None:
            return
        try:
            server.close()
        except Exception:
            pass

    def _transport_send(self, msg, to_email: str) -> None:
        """
        One fresh connection per send (sends are minutes apart by design and
        providers drop idle SMTP sessions).

        Never a double send: only a failure that happened before the message
        data was handed over, or an explicit 4xx reply to DATA, is retried
        (TransientSendError). A dropped connection or timeout during or after
        DATA is "delivery unknown" and is not retried. Once send_message has
        returned the server has accepted the message, so a failing QUIT is
        only logged.
        """
        if not (self.host and self.user and self._password):
            raise NotDeliveredError(
                "SMTP transport is not configured: set OUTREACH_SMTP_HOST, "
                "OUTREACH_SMTP_USER and OUTREACH_SMTP_PASSWORD"
            )

        try:
            server = self._connect()
        except Exception as e:
            raise self._before_data_error(e, to_email) from e

        # smtplib's sendmail calls self.data(); seeing that call tells us
        # whether a failure came before or during/after the message data.
        phase = {"data": False}
        real_data = server.data

        def tracked_data(*args, **kwargs):
            phase["data"] = True
            return real_data(*args, **kwargs)

        server.data = tracked_data
        try:
            refused = server.send_message(
                msg, from_addr=self.from_email,
                to_addrs=self._envelope_recipients(to_email, msg),
            )
        except Exception as e:
            self._close(server)
            if phase["data"]:
                raise self._during_data_error(e) from e
            raise self._before_data_error(e, to_email) from e

        if refused:
            print(f"[SMTP] {self.host} accepted the message but refused some recipients: {refused}")
        try:
            server.quit()
        except Exception as e:
            print(f"[SMTP] QUIT after an accepted message failed (ignored, not retried): {e}")
            self._close(server)
        primary = (to_email or "").strip().lower()
        refused_primary = [addr for addr in (refused or {}) if str(addr).strip().lower() == primary]
        if primary and refused_primary:
            # The server took the message only for the other envelope
            # recipients (a BCC copy, co-recipients): the lead did not get it.
            # Permanent, never retried, and the caller must not log it as sent.
            raise RecipientRefusedError(
                f"{self.host} refused the recipient {to_email}: {refused[refused_primary[0]]}. "
                "The message was not delivered to them."
            )

    def _before_data_error(self, e: Exception, to_email: str) -> Exception:
        """Classify a failure before DATA: nothing was handed over, so a
        temporary one (4xx, dropped connection, timeout) is safe to retry."""
        if isinstance(e, smtplib.SMTPAuthenticationError):
            # Retrying a bad credential just delays the same failure.
            return NotDeliveredError(
                f"{self.host} rejected the login for {self.user}: {e}. Check "
                "OUTREACH_SMTP_PASSWORD (for Google Workspace, an App Password with "
                "2-Step Verification on, not the account password)."
            )
        if isinstance(e, smtplib.SMTPNotSupportedError):
            return NotDeliveredError(
                f"{self.host}:{self.port} does not support STARTTLS ({e}); use the provider's "
                "submission port (587 with STARTTLS, or 465 for implicit TLS)."
            )
        if isinstance(e, ssl.SSLError):
            # Includes a certificate that does not verify: never worth retrying.
            return NotDeliveredError(f"TLS with {self.host}:{self.port} failed: {e}")
        if isinstance(e, smtplib.SMTPSenderRefused):
            if 400 <= e.smtp_code < 500:
                return TransientSendError(f"SMTP temporary refusal of the sender {e.smtp_code}: {e.smtp_error}")
            return NotDeliveredError(
                f"{self.host} refused the sender address {self.from_email}: {e}. It must be "
                "the authenticated mailbox or an alias it is allowed to send as."
            )
        if isinstance(e, smtplib.SMTPRecipientsRefused):
            codes = [code for code, _ in (e.recipients or {}).values()]
            if codes and all(400 <= c < 500 for c in codes):
                return TransientSendError(f"SMTP temporary refusal of the recipients: {e.recipients}")
            return NotDeliveredError(f"{self.host} refused the recipient {to_email}: {e.recipients}")
        if isinstance(e, smtplib.SMTPResponseException):
            if 400 <= e.smtp_code < 500:
                return TransientSendError(f"SMTP temporary error {e.smtp_code}: {e.smtp_error}")
            # An explicit 5xx reply before the message data: nothing was taken.
            return NotDeliveredError(f"SMTP error {e.smtp_code}: {e.smtp_error}")
        if isinstance(e, (smtplib.SMTPServerDisconnected, socket.timeout, OSError)):
            return TransientSendError(f"SMTP connection problem ({self.host}:{self.port}): {e}")
        return Exception(f"SMTP error ({self.host}): {e}")

    def _during_data_error(self, e: Exception) -> Exception:
        """Classify a failure once DATA started. Only an explicit 4xx reply to
        DATA means the server did not take the message; anything else may have
        delivered it, so it is never retried."""
        if isinstance(e, smtplib.SMTPResponseException):
            if 400 <= e.smtp_code < 500:
                return TransientSendError(f"SMTP temporary error on DATA {e.smtp_code}: {e.smtp_error}")
            return Exception(f"SMTP error {e.smtp_code}: {e.smtp_error}")
        return DeliveryUnknownError(
            f"Delivery unknown: the connection to {self.host} failed during or after the message "
            f"data ({type(e).__name__}: {e}). The message may have been delivered, so it was not "
            "retried. Check the outreach mailbox's Sent folder before sending again."
        )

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
