"""
Global AI switch (owner decision D8, docs/outreach-brief.md).

AI_CALLS_ENABLED (env, default false) turns off every paid AI API call in the
app: the audit and copy providers in analyzer/ai_audit.py, the social outreach
copy, the vision gates in analyzer/visuals.py and importer/audit_runner.py,
and the contact discovery web_fetch in enrichment/decision_maker.py. The
outreach flow (outreach/) never uses AI and keeps working.

Every provider call helper is wrapped with @guarded (or checks ai_enabled()
first where its contract is "never raises"), so the switch is enforced where
the request is made, not route by route. app.py turns AIDisabled into a 409
{"code": "ai_disabled", "message": MESSAGE}.
"""
import functools

import config

CODE = "ai_disabled"
MESSAGE = "AI is turned off (AI_CALLS_ENABLED=false)."


class AIDisabled(Exception):
    """A paid AI call was refused because AI_CALLS_ENABLED is off."""

    code = CODE

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)
        self.message = message

    def to_detail(self) -> dict:
        return {"code": self.code, "message": self.message}


def ai_enabled() -> bool:
    """Read at call time, so the live config value (and a test's patch) wins."""
    return getattr(config, "AI_CALLS_ENABLED", False) is True


def require_ai() -> None:
    """Raise AIDisabled unless the switch is on."""
    if not ai_enabled():
        raise AIDisabled()


def guarded(fn):
    """Decorator for a provider call helper: refuse before any work is done.
    Applied outside the helper's own try/except, so AIDisabled is never
    swallowed as an ordinary provider error."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        require_ai()
        return fn(*args, **kwargs)

    return wrapper
