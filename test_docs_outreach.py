"""Docs gate for the outreach rework: env vars documented, schema version current."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLAUDE = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
ENV_EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")

# config.py names added between commits 56d8e5e and HEAD of the outreach rework
# (git diff 56d8e5e HEAD -- config.py). WEEKLY_SEND_CAP_MIN/MAX and
# DEFAULT_MAIN_SENDING_DOMAINS are constants, not env vars. AI_CALLS_ENABLED
# was documented by task 15 and stays in the list.
NEW_CONFIG_NAMES = [
    "AI_CALLS_ENABLED", "WEEKLY_SEND_CAP", "WEEKLY_SEND_WARN", "LEGACY_COLD_SENDS",
    "MAIN_SENDING_DOMAINS", "OUTREACH_FROM_EMAIL", "OUTREACH_REQUIRED",
    "OUTREACH_PROVIDER", "OUTREACH_FROM_NAME", "OUTREACH_REPLY_TO",
    "OUTREACH_SMTP_HOST", "OUTREACH_SMTP_PORT", "OUTREACH_SMTP_USER",
    "OUTREACH_SMTP_PASSWORD", "OUTREACH_IMAP_HOST", "OUTREACH_IMAP_USER",
    "OUTREACH_IMAP_PASSWORD", "OUTREACH_PROOF_LINE", "OUTREACH_SIGN_OFF",
    "OUTREACH_FOLLOWUP_ATTACH_PDF", "OUTREACH_AUDIT_MAX_AGE_DAYS",
    "OUTREACH_SEND_GAP_MIN_S", "OUTREACH_SEND_GAP_MAX_S", "OUTREACH_BATCH_LEASE_S",
    "OUTREACH_FOLLOWUP_LAST_DAY", "REPLY_POLL_MINUTES", "OUTREACH_PREP_API_KEY",
    # final review fix round (2026-11-20)
    "OUTREACH_FOLLOWUPS_IN_APP", "OUTREACH_PREP_LOCK_HOURS",
    # Audit with Claude (2026-11-23)
    "OUTREACH_LIVE_AUDIT", "LIVE_AUDIT_BROWSER", "LIVE_AUDIT_APP_URL", "LIVE_AUDIT_MAX_MINUTES",
    # Sonnet default for Claude runs (2026-11-23)
    "PREP_CLAUDE_MODEL", "OUTREACH_TEST_EMAILS",
]


def _section4():
    m = re.search(r"^## 4\. .*?(?=^## 5\. )", CLAUDE, re.S | re.M)
    assert m, "CLAUDE.md section 4 not found"
    return m.group(0)


def test_new_config_names_in_claude_section_4():
    s4 = _section4()
    missing = [n for n in NEW_CONFIG_NAMES if f"`{n}`" not in s4]
    assert not missing, f"missing from CLAUDE.md section 4: {missing}"


def test_new_config_names_in_env_example():
    missing = [n for n in NEW_CONFIG_NAMES
               if not re.search(rf"^#?\s*{n}=", ENV_EXAMPLE, re.M)]
    assert not missing, f"missing from .env.example: {missing}"


def test_claude_states_current_schema_version():
    src = (ROOT / "storage" / "db.py").read_text(encoding="utf-8")
    latest = max(int(n) for n in re.findall(r"schema_version < (\d+)", src))
    assert f"current schema version is **{latest}**" in CLAUDE
    assert not re.search(r"current schema version is \*\*(?!%d\*\*)\d+\*\*" % latest, CLAUDE)


def test_outreach_section_and_trial_gate_present():
    assert "### 5.16" in CLAUDE
    assert "Trial gate" in CLAUDE
    assert "2026-11-17" in CLAUDE.split("## 13. Changelog", 1)[1]
