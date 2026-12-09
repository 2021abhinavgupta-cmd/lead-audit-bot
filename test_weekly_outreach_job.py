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
    "/api/check-replies",
    "/api/generate-followup",
    "/api/social/drafts",
    "/api/social/audit",
    "/api/audit",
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
                  "POST /api/outreach/leads/{id}/queue", "CLIENT"):
        assert route in PROMPT
    for field in ("brand_observation", "findings", "severity", "label", "detail", "why", "fix",
                  "numbers", "audited_on", "auditor", "stat_choice"):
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


def test_ps1_uses_claude_print_mode_with_configurable_model_and_allowlist():
    assert "claude" in PS1 and "-p" in PS1 and "PREP_CLAUDE_MODEL" in PS1 and "--model $model" in PS1
    assert '"claude-sonnet-5-5"' in PS1 and "opus" not in PS1.lower().replace("(claude -p", "") and "--allowedTools" in PS1
    assert "dangerously-skip-permissions" not in PS1
    assert "curl" not in PS1 and "printf" not in PS1 and "base64" not in PS1
    assert "outreach_prep_client.py" in PS1 and "--max-turns" in PS1
    assert "LEAD_AUDIT_API_URL" in PS1 and "LEAD_AUDIT_API_KEY" in PS1
    assert "Get-Command claude" in PS1
    assert "weekly-outreach-prompt.md" in PS1
    assert "-ExecutionTimeLimit" in PS1 and "-StartWhenAvailable" in PS1 and "-Force" in PS1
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
    assert "claude -p" in SH and '--model "$MODEL"' in SH and "PREP_CLAUDE_MODEL:-claude-sonnet-5-5" in SH and "opus" not in SH.lower() and "--allowedTools" in SH
    assert "dangerously-skip-permissions" not in SH
    assert "curl" not in SH and "outreach_prep_client.py" in SH and "--max-turns" in SH
    assert "--install" in SH and "--uninstall" in SH and "crontab" in SH
    assert "LEAD_AUDIT_API_URL" in SH and "LEAD_AUDIT_API_KEY" in SH
    assert "command -v claude" in SH
    assert "WEEKLY_PREP_MAX_LEADS" in SH and "WEEKLY_PREP_MAX_LEADS" in PS1
    assert "data/logs" in SH and "data" in PS1 and "logs" in PS1


def test_readme_documents_job():
    for needle in ("weekly-outreach-prep", "-Install", "--install", "-Uninstall", "LEAD_AUDIT_API_URL",
                   "LEAD_AUDIT_API_KEY", "claude login", "data/weekly-prep", "Playwright", "never sends", "OUTREACH_PREP_API_KEY", "chmod +x"):
        assert needle in README, needle


def test_prompt_uses_client_not_curl():
    assert "curl -" not in PROMPT and "body.json" not in PROMPT
    assert "put-audit" in PROMPT and "upload-shot" in PROMPT and "manual` field is null" in PROMPT


def test_gitattributes_line_endings():
    text = (ROOT / ".gitattributes").read_text()
    assert "*.sh text eol=lf" in text and "*.ps1 text eol=crlf" in text


def test_cron_line_quotes_path():
    assert 'CRON_LINE="0 7 * * 1 \\"$REPO/$MARK\\""' in SH


def _client():
    import importlib.util
    spec = importlib.util.spec_from_file_location("outreach_prep_client", ROOT / "deploy" / "outreach_prep_client.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_client_route_table_has_only_the_seven_calls():
    client = _client()
    assert sorted(client.ROUTES.values()) == sorted([
        ("GET", "/api/outreach/meta"), ("GET", "/api/sending/status"), ("GET", "/api/outreach/leads"),
        ("GET", "/api/outreach/leads/{id}/audit"), ("PUT", "/api/outreach/leads/{id}/audit"),
        ("POST", "/api/outreach/leads/{id}/audit/screenshots"), ("POST", "/api/outreach/leads/{id}/queue")])


def test_client_builds_requests_and_refuses_other_commands(tmp_path, monkeypatch):
    import base64
    import json
    import pytest
    client = _client()
    shot = tmp_path / "a.png"
    shot.write_bytes(b"\x89PNG-data")
    monkeypatch.setenv("WEEKLY_PREP_SHOTS_DIR", str(tmp_path))
    args = client._parser().parse_args(["upload-shot", "7", str(shot), "--caption", "hi", "--finding", "2"])
    method, url, body = client.build_request("upload-shot", args, "http://x:1")
    payload = json.loads(body)
    assert (method, url) == ("POST", "http://x:1/api/outreach/leads/7/audit/screenshots")
    assert base64.b64decode(payload["content_base64"]) == b"\x89PNG-data"
    assert payload["finding"] == 2 and payload["caption"] == "hi"
    monkeypatch.delenv("LEAD_AUDIT_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        client.main(["meta"])
    with pytest.raises(SystemExit):
        client._parser().parse_args(["batches"])


def test_client_reads_only_inside_weekly_prep(tmp_path, monkeypatch):
    import pytest
    client = _client()
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    monkeypatch.delenv("WEEKLY_PREP_SHOTS_DIR", raising=False)
    args = client._parser().parse_args(["put-audit", "1", str(outside)])
    with pytest.raises(SystemExit):
        client.build_request("put-audit", args, "http://x")
    with pytest.raises(SystemExit):  # dot-dot out of the allowed folder
        client._read(str(ROOT / "data" / "weekly-prep" / ".." / ".." / "config.py"))
    monkeypatch.setenv("WEEKLY_PREP_SHOTS_DIR", str(tmp_path))
    assert client._read(str(outside)) == b"x"


def test_readme_documents_hardening():
    for needle in ("prep_key_misconfigured", "API_KEY` must also be set", "--output-dir",
                   "WEEKLY_PREP_SHOTS_DIR", "--strict-mcp-config"):
        assert needle in README, needle


# ---- final review item 1: prep lock around the run, strict MCP config, honest docs

def _launcher():
    import importlib.util
    spec = importlib.util.spec_from_file_location("prep_launcher", ROOT / "deploy" / "prep_launcher.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_scripts_lock_around_claude_and_always_unlock():
    for text, on_call, run_call, off_call in ((PS1, "$launcher lock on", "& claude -p", "$launcher lock off"),
                                              (SH, '"$LAUNCHER" lock on', "\nclaude -p", '"$LAUNCHER" lock off')):
        assert "prep_launcher.py" in text
        on, run, off = text.index(on_call), text.index(run_call), text.index(off_call)
        assert on < run, "the lock must be on before claude starts"
        assert text.count(on_call) == 1
        assert "--strict-mcp-config" in text and "--mcp-config" in text
        assert "mcp-config --out" in text
    # PowerShell: released in a finally block after the claude call
    assert PS1.index("try {") < PS1.index("& claude -p") < PS1.index("finally {") < PS1.rindex("lock off")
    # sh: released by an EXIT trap set before the lock is taken
    assert SH.index("trap release_lock EXIT") < SH.index('"$LAUNCHER" lock on 2>&1')
    assert "INT TERM" in SH
    # if the lock cannot be turned on, claude never starts
    assert "did not turn the prep lock on; the run did not start" in PS1
    assert "did not turn the prep lock on; the run did not start" in SH


def test_the_claude_run_may_run_the_annotate_helper_and_nothing_else_new():
    start = PS1.index("$allowed = @(")
    allowed_ps1 = PS1[start:PS1.index("\n)", start)]
    assert '"Bash(${annotate}:*)"' in allowed_ps1 and '$annotate = "$py deploy/annotate_shot.py"' in PS1
    assert allowed_ps1.count("Bash(") == 2
    line = next(l for l in SH.splitlines() if l.startswith("claude -p"))
    assert '"Bash(${ANNOTATE}:*)"' in line and 'ANNOTATE="$PY deploy/annotate_shot.py"' in SH
    assert line.split("--disallowedTools")[0].count("Bash(") == 2
    assert "Annotate command" in PROMPT and "ANNOTATE IN.png OUT.png --box" in PROMPT
    assert "mark the thing you point at before uploading" in PROMPT.lower()


def test_the_claude_run_cannot_run_the_launcher():
    allowed_ps1 = PS1[PS1.index("$allowed = @("):PS1.index(")", PS1.index("$allowed = @("))]
    assert "prep_launcher" not in allowed_ps1 and "launcher" not in allowed_ps1
    line = next(l for l in SH.splitlines() if l.startswith("claude -p"))
    assert "prep_launcher" not in line and "LAUNCHER" not in line
    assert "prep-lock" not in PROMPT.split("## Never", 1)[0]


def test_launcher_mcp_config_blocks_the_app_origins(tmp_path):
    import json
    launcher = _launcher()
    env = {"LEAD_AUDIT_API_URL": "http://192.168.1.5:8000/", "WEEKLY_PREP_BLOCKED_ORIGINS":
           "https://vidit.example.ts.net; http://localhost:8000"}
    origins = launcher.blocked_origins(env)
    assert origins == ["http://localhost:8000", "http://127.0.0.1:8000", "http://192.168.1.5:8000",
                       "https://vidit.example.ts.net"]
    template = json.loads((ROOT / "deploy" / "weekly-outreach-mcp.json").read_text(encoding="utf-8"))
    assert list(template["mcpServers"]) == ["playwright"]
    cfg = launcher.build_mcp_config(template, "playwright", origins, str(tmp_path / "work"))
    assert list(cfg["mcpServers"]) == ["playwright"]
    args = cfg["mcpServers"]["playwright"]["args"]
    assert args[0].startswith("@playwright/mcp")
    assert args.count("--output-dir") == 1 and args[args.index("--output-dir") + 1] == str(tmp_path / "work")
    assert args[args.index("--blocked-origins") + 1] == ";".join(origins)
    out = tmp_path / "mcp.json"
    monkey_env = {"LEAD_AUDIT_API_URL": "http://localhost:8000"}
    written = launcher.write_mcp_config(str(out), "browser", monkey_env)
    assert json.loads(out.read_text(encoding="utf-8")) == written and list(written["mcpServers"]) == ["browser"]
    assert launcher.WORK_DIR.endswith(str(Path("data") / "weekly-prep" / "work"))


def test_launcher_lock_call(monkeypatch):
    import io
    import json
    launcher = _launcher()
    sent = {}

    class _Resp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(req, timeout=None):
        sent.update(url=req.full_url, method=req.get_method(), body=json.loads(req.data),
                    key=req.get_header("X-api-key"))
        body = {"on": sent["body"]["on"]}
        if body["on"]:
            body["token"] = "tok"
        return _Resp(json.dumps(body).encode())

    monkeypatch.setattr(launcher._OPENER, "open", fake_open)
    env = {"LEAD_AUDIT_API_URL": "http://localhost:8000/", "LEAD_AUDIT_API_KEY": "prep-key"}
    assert launcher.set_lock(True, env) == 0
    assert sent == {"url": "http://localhost:8000/api/outreach/prep-lock", "method": "POST",
                    "body": {"on": True}, "key": "prep-key"}
    assert launcher.set_lock(False, env, token="tok") == 0 and sent["body"] == {"on": False, "token": "tok"}

    def refused(req, timeout=None):
        import urllib.error
        raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO(b'{"detail": {}}'))

    monkeypatch.setattr(launcher._OPENER, "open", refused)
    assert launcher.set_lock(True, env) == 1


def test_docs_are_honest_about_the_layers():
    import re as _re
    low = README.lower()
    assert "prep lock" in low and "soft layer" in low and "dedicated os user" in low
    assert "nothing else can reach the app" not in PS1 + SH + README
    assert "prep_running" in README and "OUTREACH_PREP_LOCK_HOURS" in README
    assert "WEEKLY_PREP_BLOCKED_ORIGINS" in README and "--blocked-origins" in README
    assert not _re.search(r"the scripts do not use it by default", README)
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    block = src[src.index("# The weekly prep job's key"):src.index("PREP_KEY_ROUTES = (")]
    assert "soft layer" in block and "prep lock" in block
