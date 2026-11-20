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
owner for long. A stored expiry later than now + that limit is treated as
now + the limit. A read error counts as locked (fail closed).
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from storage import db

LOCK_KEY = "outreach_prep_lock_until"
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


def _until(now: datetime) -> datetime | None:
    """The live expiry (aware UTC), or None when off or expired. Raises on a
    read error (callers decide)."""
    raw = (db.get_setting(LOCK_KEY) or "").strip()
    if not raw:
        return None
    try:
        until = datetime.strptime(raw[:19], _SQL_TIME).replace(tzinfo=timezone.utc)
    except ValueError:
        # Unparseable but present: treat as a fresh lock, capped as usual.
        until = now + timedelta(hours=lock_hours())
    if until <= now:
        return None
    return min(until, now + timedelta(hours=lock_hours()))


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


def set_lock(on: bool, now: datetime | None = None) -> dict:
    """Turn the lock on (expiry now + lock_hours) or off. Returns state()."""
    now = now or _now()
    if on:
        until = now + timedelta(hours=lock_hours())
        db.set_setting(LOCK_KEY, until.strftime(_SQL_TIME))
        print(f"[PrepLock] Weekly prep running: sending controls locked until "
              f"{until.astimezone(_IST).strftime('%H:%M')} IST.")
    else:
        db.set_setting(LOCK_KEY, "")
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
