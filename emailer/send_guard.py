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

Caps: check() also enforces the weekly cap (Monday 00:00 Asia/Kolkata reset,
owner editable through the app_settings row `weekly_send_cap`) and the rolling
24h DAILY_EMAIL_LIMIT, both counted from email_history, so every path that
logs its sends (first touches, follow-ups, social emails) counts.
"""

from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from zoneinfo import ZoneInfo

import config
from storage import db

_PAUSE_KEY = "sending_paused"
_WEEKLY_CAP_KEY = "weekly_send_cap"
_IST = ZoneInfo("Asia/Kolkata")
_SQL_TIME = "%Y-%m-%d %H:%M:%S"

# Sectors the legacy routes never cold email, whatever LEGACY_COLD_SENDS says.
NEVER_COLD_SECTORS = ("agriculture", "textile")

PAUSED_MESSAGE = (
    "Sending is paused. Nothing is sent from any tab, the scheduler or follow-ups."
)


class SendRefused(Exception):
    """A send the guard will not allow. http_status: 423 paused, 409 sender
    problems and legacy cold sends, 429 the weekly or daily cap. `extra` is
    merged into the HTTP detail (counts for the caps)."""

    def __init__(self, code: str, message: str, http_status: int = 409,
                 problems: list[str] | None = None, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.problems = list(problems or [])
        self.extra = dict(extra or {})

    def to_detail(self) -> dict:
        detail = {**self.extra, "message": self.message, "code": self.code}
        if self.problems:
            detail["problems"] = list(self.problems)
        return detail


def is_paused() -> bool:
    try:
        return db.get_setting(_PAUSE_KEY) != "0"
    except Exception as e:
        print(f"[SendGuard] Could not read the pause setting ({e}); treating sending as paused.")
        return True


def normalise_domain(domain: str) -> str:
    """Lower case, no trailing dot, IDNA (punycode) encoded. IDNA's nameprep
    folds compatibility forms, so a fullwidth spelling of a domain becomes the
    plain one; a genuinely non ASCII label becomes "xn--..." (see is_idn)."""
    d = (domain or "").strip().lower().rstrip(".")
    if not d:
        return ""
    try:
        return d.encode("idna").decode("ascii").lower()
    except Exception:
        return d


def is_idn(domain: str) -> bool:
    """True for an internationalised (non ASCII) domain, e.g. a Cyrillic look-alike."""
    d = normalise_domain(domain)
    return (not d.isascii()) or any(label.startswith("xn--") for label in d.split("."))


def domain_of(email: str) -> str:
    """Normalised domain of an address (display names allowed); "" if there is none."""
    address = parseaddr((email or "").strip())[1].strip()
    if "@" not in address:
        return ""
    return normalise_domain(address.rsplit("@", 1)[1])


def bare_address(value: str) -> str:
    """The address part of "Name <addr>" (or of a bare address), stripped."""
    return parseaddr((value or "").strip())[1].strip()


def is_main_domain(domain: str) -> bool:
    """True for a MAIN_SENDING_DOMAINS domain or any subdomain of one."""
    d = normalise_domain(domain)
    if not d:
        return False
    # Re-normalised on every call, so a list set at runtime (empty, "@x.", " x ")
    # can never turn the check off.
    main = [normalise_domain(m) for m in config.parse_main_sending_domains(config.MAIN_SENDING_DOMAINS)]
    return any(d == m or d.endswith("." + m) for m in main)


_BAD_ADDRESS_CHARS = set(' <>()[],;:"\\')


def address_problems(value: str, setting: str, main_domain_reason: str) -> list[str]:
    """Why `value` cannot be used as the outreach address in `setting`: a line
    break, a display name or list, not an address, a non ASCII (look-alike)
    domain, or a main domain. Empty list when it is fine."""
    raw = (value or "").strip()
    if "\r" in raw or "\n" in raw:
        return [f"{setting} contains a line break."]
    name, address = parseaddr(raw)
    if "@" not in address:
        return [f"{setting} ({raw}) is not a valid email address."]
    if name or address != raw:
        return [
            f"{setting} ({raw}) must be a bare address like name@example.com, with no "
            "display name (the name goes in OUTREACH_FROM_NAME)."
        ]
    local, _, domain_part = address.rpartition("@")
    if not local or not domain_part or "." not in domain_part or _BAD_ADDRESS_CHARS & set(address):
        return [f"{setting} ({raw}) is not a valid email address."]
    domain = domain_of(address)
    if is_idn(domain):
        return [
            f"{setting} ({raw}) is on an internationalised domain; use a plain ASCII domain "
            "(look-alike domains are refused)."
        ]
    if is_main_domain(domain):
        return [f"{setting} ({raw}) is on the main domain ({domain}); {main_domain_reason}"]
    return []


def identity_problems() -> list[str]:
    """Problems with OUTREACH_FROM_EMAIL itself: missing, malformed, a display
    name, a look-alike or a main domain."""
    address = (config.OUTREACH_FROM_EMAIL or "").strip()
    if not address:
        return [
            "No outreach sender is configured: set OUTREACH_FROM_EMAIL to a mailbox "
            "on a separate outreach domain."
        ]
    return address_problems(
        address, "OUTREACH_FROM_EMAIL", "cold outreach must come from a separate domain."
    )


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


def check(from_email: str, to_email: str, *, kind: str = "first_touch",
          reply_to: str | None = None) -> None:
    """Raise SendRefused unless an email From `from_email` (with replies going
    to `reply_to`, when the caller knows it) may be sent now. Order: pause
    (423), sender (409), weekly cap (429), daily cap (429)."""
    if is_paused():
        raise SendRefused("sending_paused", PAUSED_MESSAGE, 423)
    # Nothing ever goes out From (or with replies to) a main domain, whatever
    # OUTREACH_REQUIRED says; turning it off only drops the "must be the
    # outreach domain" rule.
    _check_main_domain(from_email, reply_to)
    if config.OUTREACH_REQUIRED:
        _check_sender(from_email, reply_to)
    _check_caps()


# ---- caps ------------------------------------------------------------------

def _valid_cap(value) -> int | None:
    try:
        cap = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if config.WEEKLY_SEND_CAP_MIN <= cap <= config.WEEKLY_SEND_CAP_MAX:
        return cap
    return None


def weekly_cap() -> int:
    """The owner's setting (app_settings `weekly_send_cap`) when it is a valid
    1 to 500, else WEEKLY_SEND_CAP from the environment, else 30."""
    try:
        stored = _valid_cap(db.get_setting(_WEEKLY_CAP_KEY))
    except Exception as e:
        print(f"[SendGuard] Could not read the weekly cap setting ({e}); using WEEKLY_SEND_CAP.")
        stored = None
    if stored is not None:
        return stored
    return _valid_cap(getattr(config, "WEEKLY_SEND_CAP", None)) or 30


def weekly_warn_at(cap: int) -> int:
    """WEEKLY_SEND_WARN when set explicitly (never above the cap), otherwise
    floor(cap * 5 / 6), so 25 for a cap of 30. At least 1."""
    explicit = getattr(config, "WEEKLY_SEND_WARN", None)
    if explicit is not None:
        try:
            return max(1, min(int(explicit), cap))
        except (TypeError, ValueError):
            pass
    return max(1, cap * 5 // 6)


def set_weekly_cap(cap: int) -> int:
    """Store the owner's weekly cap. ValueError outside 1 to 500."""
    value = _valid_cap(cap)
    if value is None or isinstance(cap, bool):
        raise ValueError(
            f"The weekly cap must be a whole number from {config.WEEKLY_SEND_CAP_MIN} "
            f"to {config.WEEKLY_SEND_CAP_MAX}."
        )
    db.set_setting(_WEEKLY_CAP_KEY, str(value))
    print(f"[SendGuard] Weekly send cap set to {value}.")
    return value


def week_start_utc(now: datetime | None = None) -> datetime:
    """Start of the current sending week, Monday 00:00 Asia/Kolkata, as a
    naive UTC datetime. `now` is naive UTC (default: the current time)."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local = now.astimezone(_IST)
    monday = (local - timedelta(days=local.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return monday.astimezone(timezone.utc).replace(tzinfo=None)


def weekly_usage(now: datetime | None = None) -> dict:
    """This week's sends against the cap: sent, cap, warn_at, remaining,
    warning (sent >= warn_at), blocked (sent >= cap), week_start_ist and
    resets_at_ist (ISO strings with the +05:30 offset)."""
    start = week_start_utc(now)
    sent = db.count_emails_sent_since(start.strftime(_SQL_TIME))
    cap = weekly_cap()
    warn_at = weekly_warn_at(cap)
    start_ist = start.replace(tzinfo=timezone.utc).astimezone(_IST)
    return {
        "sent": sent,
        "cap": cap,
        "warn_at": warn_at,
        "remaining": max(0, cap - sent),
        "warning": sent >= warn_at,
        "blocked": sent >= cap,
        "week_start_ist": start_ist.isoformat(),
        "resets_at_ist": (start_ist + timedelta(days=7)).isoformat(),
    }


def daily_usage() -> dict:
    """The rolling 24h DAILY_EMAIL_LIMIT: sent, limit, remaining, blocked."""
    sent = db.count_emails_sent_today()
    limit = config.DAILY_EMAIL_LIMIT
    return {"sent": sent, "limit": limit, "remaining": max(0, limit - sent), "blocked": sent >= limit}


def _check_caps() -> None:
    weekly = weekly_usage()
    if weekly["blocked"]:
        raise SendRefused(
            "weekly_cap",
            f"Weekly sending cap reached ({weekly['sent']} of {weekly['cap']} this week). "
            "It resets on Monday at 00:00 India time; the owner can change the cap in the "
            "sending banner.",
            429,
            extra={"sent": weekly["sent"], "cap": weekly["cap"], "remaining": 0,
                   "resets_at_ist": weekly["resets_at_ist"]},
        )
    daily = daily_usage()
    if daily["blocked"]:
        raise SendRefused(
            "daily_cap",
            f"Daily sending limit reached ({daily['sent']}/{daily['limit']} in the last 24h).",
            429,
            extra={"sent": daily["sent"], "limit": daily["limit"], "remaining": 0},
        )


# ---- legacy routes -----------------------------------------------------------

def check_legacy_route(to_email: str, *, sector: str = "") -> None:
    """The old Dashboard, Import, Social and manual follow-up routes may not
    start a cold conversation: raise SendRefused(409 legacy_cold_disabled)
    unless the recipient has genuinely replied. LEGACY_COLD_SENDS=true allows
    cold sends again, except to agriculture and textile leads.

    First, whatever LEGACY_COLD_SENDS says and even after a reply: an address
    that belongs to an outreach lead which has had a touch (day 1 sent or
    possibly sent, the follow-up, a reply or opt out after day 1) is refused
    with 409 outreach_lead_touched, so those routes can never send a third
    email (owner rule: at most two touches, a reply stops everything)."""
    address = bare_address(to_email) or to_email
    touched = db.outreach_touched_lead_ids(address)
    if touched:
        raise SendRefused(
            "outreach_lead_touched",
            f"{to_email or 'This recipient'} is an outreach lead that has already been emailed "
            "by the Outreach tab, so no other tab may email them (never more than two emails; "
            "answer a reply from the outreach mailbox).",
            409,
            extra={"lead_ids": touched},
        )
    if db.has_genuine_reply_from(address):
        return
    if (sector or "").strip().lower() in NEVER_COLD_SECTORS:
        raise SendRefused(
            "legacy_cold_disabled",
            f"{(sector or '').strip().capitalize()} leads are never cold emailed. Only someone "
            "who has replied can be emailed from this tab.",
            409,
        )
    if not getattr(config, "LEGACY_COLD_SENDS", False):
        raise SendRefused(
            "legacy_cold_disabled",
            f"{to_email or 'This recipient'} has not replied, and cold emails from this tab are "
            "off. New cold emails go through the Outreach tab.",
            409,
        )


def _check_main_domain(from_email: str, reply_to: str | None) -> None:
    """409 main_domain_sender for a From or Reply-To on MAIN_SENDING_DOMAINS
    (or a subdomain). Runs for every send, with or without OUTREACH_REQUIRED."""
    from_domain = domain_of(from_email)
    if is_main_domain(from_domain):
        raise SendRefused(
            "main_domain_sender",
            f"Refusing to send from {from_email or '(no address)'}: {from_domain} is a main "
            "domain. Cold outreach must come from the separate outreach domain.",
            409,
        )
    reply_domain = domain_of(reply_to) if reply_to else ""
    if reply_domain and is_main_domain(reply_domain):
        raise SendRefused(
            "main_domain_sender",
            f"Refusing to send: replies would go to {reply_to}, on the main domain "
            f"({reply_domain}). Replies to cold outreach must go to the outreach mailbox.",
            409,
        )


def _check_sender(from_email: str, reply_to: str | None) -> None:
    """OUTREACH_REQUIRED: the From must be the configured outreach domain
    (the main domain check has already run)."""
    from_domain = domain_of(from_email)
    if is_idn(from_domain):
        raise SendRefused(
            "outreach_sender_missing",
            f"Refusing to send from {from_email}: internationalised (non ASCII) sender "
            "domains are refused, so a look-alike of another domain can never send.",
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


def pause_if_not_ready(live_from: str | None = None) -> list[str]:
    """Run at process start (app lifespan, scheduler start). Readiness is
    checked when sending is resumed, but env vars can change across a restart:
    if sending is on and the outreach sender is no longer ready (or this
    process sends as another address), pause it and log why. Returns the
    problems that caused a pause, [] otherwise. Never resumes anything."""
    if is_paused():
        return []
    try:
        problems = unpause_blockers(live_from)
    except Exception as e:
        problems = [f"Readiness could not be checked ({e})."]
    if problems:
        db.set_setting(_PAUSE_KEY, "1")
        print(
            "[SendGuard] Sending was on, but the outreach sender is not ready after this "
            "start, so sending is now paused: " + " ".join(problems)
        )
    return problems


def status(live_from: str | None = None) -> dict:
    try:
        weekly, daily = weekly_usage(), daily_usage()
    except Exception as e:
        print(f"[SendGuard] Could not count this week's sends ({e}).")
        weekly = daily = None
    return {
        "paused": is_paused(),
        "unpause_blockers": unpause_blockers(live_from),
        "outreach": {
            "from_email": config.OUTREACH_FROM_EMAIL or "",
            "domain": domain_of(config.OUTREACH_FROM_EMAIL),
        },
        "weekly": weekly,
        "daily": daily,
    }
