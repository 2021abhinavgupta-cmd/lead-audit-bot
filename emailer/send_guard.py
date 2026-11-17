"""
The one place that decides whether an email may leave at all.

BaseSender.send_email / send_designed_email / send_followup call check()
before anything else, so every path (routes, scheduler jobs, warmup_send.py,
send_approved.py, anything added later that sends through a BaseSender) is
covered. Routes also call it first, through app._guard_send, so the operator
gets a clear HTTP answer and nothing (an import lead claim, a Sheets read) has
happened yet.

Callers must reach it as `send_guard.check(...)` (the module attribute), never
`from emailer.send_guard import check`: conftest.py swaps the attribute for a
no op in tests that are not about the guard.

State: the app_settings row `sending_paused`. Anything other than "0",
including a missing row or a read error, means paused.
"""

from email.utils import parseaddr

import config
from storage import db

_PAUSE_KEY = "sending_paused"

PAUSED_MESSAGE = (
    "Sending is paused. Nothing is sent from any tab, the scheduler or follow-ups."
)


class SendRefused(Exception):
    """A send the guard will not allow. http_status: 423 paused, 409 sender problems."""

    def __init__(self, code: str, message: str, http_status: int = 409,
                 problems: list[str] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.problems = list(problems or [])

    def to_detail(self) -> dict:
        detail = {"message": self.message, "code": self.code}
        if self.problems:
            detail["problems"] = list(self.problems)
        return detail


def is_paused() -> bool:
    try:
        return db.get_setting(_PAUSE_KEY) != "0"
    except Exception as e:
        print(f"[SendGuard] Could not read the pause setting ({e}); treating sending as paused.")
        return True


def domain_of(email: str) -> str:
    """Lower case domain of an address (display names allowed); "" if there is none."""
    address = parseaddr((email or "").strip())[1].strip()
    if "@" not in address:
        return ""
    return address.rsplit("@", 1)[1].strip().lower().rstrip(".")


def is_main_domain(domain: str) -> bool:
    """True for a MAIN_SENDING_DOMAINS domain or any subdomain of one."""
    d = (domain or "").strip().lower().rstrip(".")
    if not d:
        return False
    # Re-normalised on every call, so a list set at runtime (empty, "@x.", " x ")
    # can never turn the check off.
    main = config.parse_main_sending_domains(config.MAIN_SENDING_DOMAINS)
    return any(d == m or d.endswith("." + m) for m in main)


def identity_problems() -> list[str]:
    """Problems with OUTREACH_FROM_EMAIL itself: missing, invalid, main domain."""
    problems = []
    address = (config.OUTREACH_FROM_EMAIL or "").strip()
    domain = domain_of(address)
    if not address:
        problems.append(
            "No outreach sender is configured: set OUTREACH_FROM_EMAIL to a mailbox "
            "on a separate outreach domain."
        )
    elif not domain:
        problems.append(f"OUTREACH_FROM_EMAIL ({address}) is not a valid email address.")
    elif is_main_domain(domain):
        problems.append(
            f"OUTREACH_FROM_EMAIL ({address}) is on the main domain ({domain}); cold "
            "outreach must come from a separate domain."
        )
    return problems


def _live_sender_problems(live_from: str | None) -> list[str]:
    """The running sender must already be the outreach mailbox. Env changes
    need a restart (app.py builds its sender once at import), so a process
    started before OUTREACH_* was set would still send as the old address."""
    if live_from is None:
        return []
    outreach = parseaddr((config.OUTREACH_FROM_EMAIL or "").strip())[1].strip().lower()
    if not outreach or not domain_of(outreach):
        return []   # identity_problems already says what is missing
    live = parseaddr((live_from or "").strip())[1].strip().lower()
    if live == outreach:
        return []
    return [
        f"The running app sends as {live or '(no address)'}, not the outreach address "
        f"{outreach}. Restart the app so it picks up the OUTREACH_* settings."
    ]


def unpause_blockers(live_from: str | None = None) -> list[str]:
    """Everything that must be fixed before sending may resume: the outreach
    address, the full outreach mailbox setup (sender credentials and IMAP, see
    outreach_config.readiness) and, when given, the From of the sender the
    running process will actually use. Deduplicated, in order."""
    from emailer import outreach_config   # imported here: it imports this module

    problems = []
    for problem in (
        identity_problems()
        + outreach_config.readiness()["problems"]
        + _live_sender_problems(live_from)
    ):
        if problem not in problems:
            problems.append(problem)
    return problems


def set_paused(paused: bool, *, live_from: str | None = None) -> None:
    """Pausing always works. Resuming raises SendRefused(outreach_not_ready) while
    there are unpause blockers, and the setting stays paused. `live_from` is
    the From of the sender the caller will send with (app.py passes its own)."""
    if paused:
        db.set_setting(_PAUSE_KEY, "1")
        print("[SendGuard] Sending paused.")
        return
    problems = unpause_blockers(live_from)
    if problems:
        raise SendRefused(
            "outreach_not_ready",
            "Sending cannot resume yet: " + " ".join(problems),
            409,
            problems=problems,
        )
    db.set_setting(_PAUSE_KEY, "0")
    print("[SendGuard] Sending resumed.")


def check(from_email: str, to_email: str, *, kind: str = "first_touch") -> None:
    """Raise SendRefused unless an email From `from_email` may be sent now."""
    if is_paused():
        raise SendRefused("sending_paused", PAUSED_MESSAGE, 423)
    if not config.OUTREACH_REQUIRED:
        return
    from_domain = domain_of(from_email)
    if is_main_domain(from_domain):
        raise SendRefused(
            "main_domain_sender",
            f"Refusing to send from {from_email or '(no address)'}: {from_domain} is a main "
            "domain. Cold outreach must come from the separate outreach domain.",
            409,
        )
    outreach_domain = domain_of(config.OUTREACH_FROM_EMAIL)
    if not outreach_domain or from_domain != outreach_domain:
        raise SendRefused(
            "outreach_sender_missing",
            f"Refusing to send from {from_email or '(no address)'}: it is not the configured "
            "outreach sender (OUTREACH_FROM_EMAIL"
            + (f" = {config.OUTREACH_FROM_EMAIL}" if config.OUTREACH_FROM_EMAIL else " is not set")
            + ").",
            409,
        )


def status(live_from: str | None = None) -> dict:
    return {
        "paused": is_paused(),
        "unpause_blockers": unpause_blockers(live_from),
        "outreach": {
            "from_email": config.OUTREACH_FROM_EMAIL or "",
            "domain": domain_of(config.OUTREACH_FROM_EMAIL),
        },
    }
