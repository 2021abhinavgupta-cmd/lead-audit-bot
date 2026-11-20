"""Source tests for the weekly headless Claude Code outreach prep job (Task 14, D5).
The job audits and queues; the owner reviews and the app sends."""
import re
from pathlib import Path

ROOT = Path(__file__).parent
PROMPT = (ROOT / "deploy" / "weekly-outreach-prompt.md").read_text(encoding="utf-8")
PS1 = (ROOT / "deploy" / "weekly-outreach-prep.ps1").read_text(encoding="utf-8")
SH = (ROOT / "deploy" / "weekly-outreach-prep.sh").read_text(encoding="utf-8")
README = (ROOT / "deploy" / "README.md").read_text(encoding="utf-8")

FORBIDDEN = [
    "/api/outreach/batches/cancel",
    "/api/outreach/batches",
    "/api/outreach/followups/run",
    "/retry",
    "/resolve-delivery",
    "/api/outreach/replies/tag",
    "/api/outreach/replies/seen",
    "/api/sending/pause",
    "/api/sending/weekly-cap",
    "/api/sending/test-connection",
    "/api/send-followup",
    "/api/send",
    "/api/social/send",
    "/api/outreach/archive-off-target",
    "/api/import/",
]


def _split_never():
    m = re.search(r"^## Never[^\n]*\n(.*?)(?=^## |\Z)", PROMPT, re.S | re.M)
    assert m, "prompt needs a '## Never' section"
    return PROMPT[:m.start()] + PROMPT[m.end():], m.group(1)


def test_prompt_forbids_send_endpoints():
    outside, never = _split_never()
    for path in FORBIDDEN:
        assert path in never, f"{path} missing from the never section"
    # Outside the never section no forbidden path is mentioned at all, so none
    # can read as an instruction to call it. ("/api/send" is a prefix of
    # "/api/sending/...", so match on a path boundary.)
    for path in FORBIDDEN:
        pattern = re.escape(path) + (r"(?![\w-])" if not path.endswith("/") else "")
        assert not re.search(pattern, outside), f"{path} appears outside the never section"
    assert "paid AI" in never and "log in to Instagram" in never.replace("Log in", "log in")


def test_prompt_allows_only_the_intake_routes():
    for route in ("GET /api/outreach/meta", "GET /api/sending/status", "GET /api/outreach/leads",
                  "PUT /api/outreach/leads/{id}/audit", "POST /api/outreach/leads/{id}/audit/screenshots",
                  "POST /api/outreach/leads/{id}/queue", "X-API-Key"):
        assert route in PROMPT
    for field in ("brand_observation", "findings", "severity", "label", "detail", "why", "fix",
                  "numbers", "audited_on", "auditor", "stat_choice", "content_base64"):
        assert field in PROMPT
    assert "WEEKLY_PREP_MAX_LEADS" in PROMPT and "min(" in PROMPT


def test_prompt_uses_public_instagram_only():
    low = PROMPT.lower()
    assert "public" in low and "instagram" in low
    assert re.search(r"never log in to instagram", low)
    assert "needs research" in low and "never guess" in low
    for rule in ("100 words", "no pricing", "no dashes", "no emoji", "invented numbers"):
        assert rule in low


def test_prompt_requires_summary_file():
    assert "data/weekly-prep/" in PROMPT and "YYYY-MM-DD" in PROMPT
    assert "never sends" in PROMPT.lower() or "does not send" in PROMPT.lower()


def test_ps1_uses_claude_print_mode_with_opus_and_allowlist():
    assert "claude" in PS1 and "-p" in PS1 and "opus" in PS1 and "--allowedTools" in PS1
    assert "dangerously-skip-permissions" not in PS1
    assert "Bash(curl:*)" in PS1
    assert "LEAD_AUDIT_API_URL" in PS1 and "LEAD_AUDIT_API_KEY" in PS1
    assert "Get-Command claude" in PS1
    assert "weekly-outreach-prompt.md" in PS1
    assert "Invoke-RestMethod" not in PS1 and "Invoke-WebRequest" not in PS1


def test_install_is_opt_in():
    assert "[switch]$Install" in PS1 and "[switch]$Uninstall" in PS1
    assert PS1.count("Register-ScheduledTask") == 1
    idx = PS1.index("Register-ScheduledTask")
    before = PS1[:idx]
    assert before.rfind("if ($Install)") > before.rfind("if ($Uninstall)")
    assert "Unregister-ScheduledTask" in PS1
    assert "Monday" in PS1 and "07:00" in PS1


def test_sh_parity():
    assert SH.startswith("#!/bin/sh")
    assert "claude -p" in SH and "--model opus" in SH and "--allowedTools" in SH
    assert "dangerously-skip-permissions" not in SH
    assert "Bash(curl:*)" in SH
    assert "--install" in SH and "--uninstall" in SH and "crontab" in SH
    assert "LEAD_AUDIT_API_URL" in SH and "LEAD_AUDIT_API_KEY" in SH
    assert "command -v claude" in SH
    assert "WEEKLY_PREP_MAX_LEADS" in SH and "WEEKLY_PREP_MAX_LEADS" in PS1
    assert "data/logs" in SH and "data" in PS1 and "logs" in PS1


def test_readme_documents_job():
    for needle in ("weekly-outreach-prep", "-Install", "--install", "-Uninstall", "LEAD_AUDIT_API_URL",
                   "LEAD_AUDIT_API_KEY", "claude login", "data/weekly-prep", "Playwright", "never sends"):
        assert needle in README, needle
