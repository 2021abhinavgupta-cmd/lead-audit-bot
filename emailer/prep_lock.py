"""
The prep lock: the server side guard while the weekly prep job runs.

The weekly job (deploy/weekly-outreach-prep.ps1 / .sh) runs headless Claude
Code with a real browser. The main API key is inlined into the frontend bundle
(VITE_API_KEY) and app.py serves that bundle at /, so a browser that reaches
the app could call any route with the main key. Blocking the app's origins in
the browser MCP is only a soft layer. This lock is the hard one: the launcher
script (never the Claude run) turns it on with the prep key before starting
claude and off after it exits, and while it is on every HTTP route that sends,
starts sending or changes sending, cap or delivery state answers 423
prep_running for ANY key (app.py refuse_while_prep_locked). Pausing stays
allowed. In-process jobs (the follow-up job, the scheduler) are not blocked:
the threat is HTTP from the browser, and a due follow-up must not be lost.

State: the app_settings row `outreach_prep_lock_until`, the UTC expiry
("YYYY-MM-DD HH:MM:SS"), "" when off. It expires on its own after
OUTREACH_PREP_LOCK_HOURS (default 10), so a crashed launcher cannot block the
owner for long. A stored expiry later than now + that limit, or one that
cannot be parsed, is rewritten to now + the limit when read, so it truly
expires. A read error counts as locked (fail closed).

One time token: turning the lock on returns a random token
(secrets.token_urlsafe(32)); only its sha256 is stored (row
`outreach_prep_lock_token_sha256`). Clearing the lock before it expires needs
the prep key AND that token (constant time compare), so a run that got hold
of the prep key still cannot unlock early: the launcher keeps the token in
its own memory only. While the lock is on, turning it on again is refused
(409 prep_lock_active) instead of handing out a new token.

Manual recovery when a launcher died and its token is gone: wait for the
expiry (the banner shows when); or, as a last resort, clear both rows inside
the container (see deploy/README.md for the exact command).
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from storage import db

LOCK_KEY = "outreach_prep_lock_until"
TOKEN_KEY = "outreach_prep_lock_token_sha256"
_IST = ZoneInfo("Asia/Kolkata")
_SQL_TIME = "%Y-%m-%d %H:%M:%S"
DEFAULT_HOURS = 10.0
MAX_HOURS = 24.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def lock_hours() -> float:
    """OUTREACH_PREP_LOCK_HOURS, default 10, kept between 0.25 and 24."""
    try:
        hours = float(getattr(config, "OUTREACH_PREP_LOCK_HOURS", DEFAULT_HOURS) or DEFAULT_HOURS)
    except (TypeError, ValueError):
        hours = DEFAULT_HOURS
    return min(MAX_HOURS, max(0.25, hours))


class PrepLockError(Exception):
    """A refused lock change: http_status 403 prep_lock_token, 409 prep_lock_active."""

    def __init__(self, code: str, message: str, http_status: int):
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status

    def to_detail(self) -> dict:
        return {"message": self.message, "code": self.code}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _until(now: datetime) -> datetime | None:
    """The live expiry (aware UTC), or None when off or expired. An expiry
    beyond now + the limit, or an unparseable one, is rewritten to now + the
    limit (so it really expires). Raises on a read error (callers decide)."""
    raw = (db.get_setting(LOCK_KEY) or "").strip()
    if not raw:
        return None
    limit = (now + timedelta(hours=lock_hours())).replace(microsecond=0)
    try:
        until = datetime.strptime(raw[:19], _SQL_TIME).replace(tzinfo=timezone.utc)
    except ValueError:
        until = None
    if until is None or until > limit:
        db.set_setting(LOCK_KEY, limit.strftime(_SQL_TIME))
        print(f"[PrepLock] The stored prep lock expiry was unreadable or too far ahead; it now ends at "
              f"{limit.astimezone(_IST).strftime('%H:%M')} IST.")
        until = limit
    if until <= now:
        return None
    return until


def is_on(now: datetime | None = None) -> bool:
    now = now or _now()
    try:
        return _until(now) is not None
    except Exception as e:
        print(f"[PrepLock] Could not read the prep lock ({e}); treating it as on.")
        return True


def state(now: datetime | None = None) -> dict:
    """{"on", "until_ist" (ISO with +05:30), "until_hhmm_ist", "hours"}."""
    now = now or _now()
    try:
        until = _until(now)
    except Exception as e:
        print(f"[PrepLock] Could not read the prep lock ({e}); treating it as on.")
        until = now + timedelta(hours=lock_hours())
    if until is None:
        return {"on": False, "until_ist": None, "until_hhmm_ist": None, "hours": lock_hours()}
    local = until.astimezone(_IST)
    return {"on": True, "until_ist": local.isoformat(), "until_hhmm_ist": local.strftime("%H:%M"),
            "hours": lock_hours()}


def set_lock(on: bool, token: str | None = None, now: datetime | None = None) -> dict:
    """Turn the lock on: returns state() plus "token", the one time token
    that clears it early (only its sha256 is stored); 409 prep_lock_active
    while a lock is already on. Turn it off: needs that token while the lock
    is live (403 prep_lock_token otherwise); an expired or absent lock is
    simply cleared. The token is never logged."""
    now = now or _now()
    live = _until(now) is not None
    if on:
        if live:
            raise PrepLockError(
                "prep_lock_active",
                "The prep lock is already on; the launcher that set it clears it, or it expires.", 409)
        token = secrets.token_urlsafe(32)
        until = now + timedelta(hours=lock_hours())
        # The token hash first, so a live lock never exists without it.
        db.set_setting(TOKEN_KEY, _hash(token))
        db.set_setting(LOCK_KEY, until.strftime(_SQL_TIME))
        print(f"[PrepLock] Weekly prep running: sending controls locked until "
              f"{until.astimezone(_IST).strftime('%H:%M')} IST.")
        return {**state(now), "token": token}
    if live:
        stored = (db.get_setting(TOKEN_KEY) or "").strip()
        if not token or not stored or not hmac.compare_digest(_hash(token), stored):
            raise PrepLockError(
                "prep_lock_token",
                "Clearing the prep lock early needs the token the launcher got when it set it.", 403)
    db.set_setting(LOCK_KEY, "")
    db.set_setting(TOKEN_KEY, "")
    print("[PrepLock] Weekly prep finished: sending controls unlocked.")
    return state(now)


def refusal_detail(now: datetime | None = None) -> dict:
    """The 423 detail while the lock is on."""
    s = state(now)
    when = s["until_hhmm_ist"] or "it expires"
    return {
        "message": f"Weekly prep running, sending controls locked until {when} IST. "
                   "Pausing still works; everything else here unlocks when the job ends.",
        "code": "prep_running",
        "until_ist": s["until_ist"],
    }
