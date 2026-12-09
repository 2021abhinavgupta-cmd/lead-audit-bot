"""Emailer package — sends audit reports via AWS SES or a Google Workspace mailbox."""

import config


def get_sender():
    """
    Build the sender for the configured transport (config.EMAIL_PROVIDER).

    Both senders expose the same interface, so callers never need to know
    which one they got. Defaults to SES, so an environment that has never
    heard of EMAIL_PROVIDER keeps its existing behaviour.

    Once OUTREACH_FROM_EMAIL is set, the outreach mailbox (SMTP or SES, see
    emailer/outreach_config.py) is the only sender: all mail, cold and warm,
    goes from it. Without it the legacy sender is returned, and while
    OUTREACH_REQUIRED is on the send guard refuses every send it attempts.
    """
    if (config.OUTREACH_FROM_EMAIL or "").strip():
        from emailer import outreach_config
        return outreach_config.build_sender()

    provider =(config.EMAIL_PROVIDER or "ses").strip().lower()

    if provider == "gmail":
        from emailer.gmail_sender import GmailSender
        return GmailSender()

    if provider != "ses":
        print(f"[Emailer] Unknown EMAIL_PROVIDER '{provider}' — falling back to SES.")

    from emailer.ses_sender import SESSender
    return SESSender()
