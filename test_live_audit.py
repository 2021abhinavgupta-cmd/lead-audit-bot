""""Audit with Claude" (outreach/live_audit.py and its routes). The claude
process is always a fake here: no real run, no real browser, no network."""
import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as app_module
from emailer import prep_lock
from import_test_support import use_temp_db
from outreach import audits, live_audit, store

ROOT = Path(__file__).resolve().parent
PREP = "prep-key-live"
MAIN = "main-key-live"  # replaced per test (the rate limiter buckets by key)


class FakeProc:
    """Stands in for the claude process: ends when told to, or when killed."""

    def __init__(self, cmd, **kwargs):
        self.cmd, self.kwargs, self.pid = cmd, kwargs, 999999
        self.code = None
        self.killed = False
        self.done = threading.Event()

    def finish(self, code):
        self.code = code
        self.done.set()

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.done.wait(timeout)
        return self.code

    def kill(self):
        self.killed = True
        if self.code is None:
            self.finish(-9)


@pytest.fixture
def env(monkeypatch, tmp_path):
    global MAIN
    import uuid
    MAIN = f"main-key-live-{uuid.uuid4().hex[:8]}"
    use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(audits, "SHOTS_DIR", str(tmp_path / "shots"))
    monkeypatch.setattr(live_audit, "LIVE_DIR", str(tmp_path / "live"))
    monkeypatch.setattr(live_audit, "WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(app_module.config, "API_KEY", MAIN)
    monkeypatch.setattr(app_module.config, "OUTREACH_PREP_API_KEY", PREP)
    monkeypatch.setattr(app_module.config, "OUTREACH_LIVE_AUDIT", False, raising=False)
    monkeypatch.setattr(app_module.config, "LIVE_AUDIT_BROWSER", "playwright", raising=False)
    monkeypatch.setattr(live_audit, "which", lambda name: f"C:/bin/{name}.cmd")
    procs = []

    def fake_popen(cmd, **kwargs):
        p = FakeProc(cmd, **kwargs)
        procs.append(p)
        return p

    monkeypatch.setattr(live_audit, "popen", fake_popen)
    monkeypatch.setattr(live_audit, "_kill", lambda proc: proc.kill())
    live_audit.reset_for_tests()
    yield procs
    for p in procs:
        if p.code is None:
            p.finish(0)
    _wait(lambda: not live_audit.running())
    live_audit.reset_for_tests()


def _client(key=None):
    return TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Key": key or MAIN})


def _lead(**over):
    fields = {"company": "Glow Co", "email": "founder@glowco.in", "instagram_handle": "glowco",
              "industry": "d2c_ecommerce", "geography": "india", "sells_d2c": True, "brand_visible": True}
    fields.update(over)
    return store.create_lead(fields)


def _wait(cond, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _enable(monkeypatch):
    monkeypatch.setattr(app_module.config, "OUTREACH_LIVE_AUDIT", True)


# ---------------------------------------------------------------- guards

def test_off_by_default_with_a_plain_reason(env):
    assert app_module.config.OUTREACH_LIVE_AUDIT is False
    lead = _lead()
    r = _client().post(f"/api/outreach/leads/{lead}/live-audit")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "live_audit_disabled"
    assert "OUTREACH_LIVE_AUDIT=true" in r.json()["detail"]["message"]
    status = _client().get("/api/outreach/live-audit").json()
    assert status["enabled"] is False and status["problems"][0]["code"] == "live_audit_disabled"
    assert env == [] and not prep_lock.is_on()


def test_config_default_is_off_and_playwright():
    import config
    assert "OUTREACH_LIVE_AUDIT\", \"false\"" in (ROOT / "config.py").read_text(encoding="utf-8")
    assert config.LIVE_AUDIT_BROWSER in ("playwright", "chrome")


@pytest.mark.parametrize("missing,code", [("claude", "claude_missing"), ("python", "python_missing"),
                                          ("npx", "npx_missing")])
def test_refused_without_the_tools(env, monkeypatch, missing, code):
    _enable(monkeypatch)
    monkeypatch.setattr(live_audit, "which", lambda name: None if name == missing else f"/bin/{name}")
    r = _client().post(f"/api/outreach/leads/{_lead()}/live-audit")
    assert r.status_code == 409 and r.json()["detail"]["code"] == code
    assert env == [] and not prep_lock.is_on()


def test_refused_without_a_separate_prep_key(env, monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(app_module.config, "OUTREACH_PREP_API_KEY", MAIN)
    r = _client().post(f"/api/outreach/leads/{_lead()}/live-audit")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "prep_key_missing"


def test_refused_for_leads_it_must_not_touch(env, monkeypatch):
    _enable(monkeypatch)
    c = _client()
    sent = _lead(status="sent_1", instagram_handle="a1")
    no_ig = _lead(instagram_handle="", email="x@y.in", website="", company="")
    archived = _lead(instagram_handle="a3", email="z@y.in")
    store.update_lead(archived, archived_at="2026-11-20 10:00:00")
    for lead, code in ((sent, "lead_in_sequence"), (no_ig, "no_instagram"), (archived, "lead_archived")):
        r = c.post(f"/api/outreach/leads/{lead}/live-audit")
        assert r.status_code == 409 and r.json()["detail"]["code"] == code, code
    assert c.post("/api/outreach/leads/99999/live-audit").status_code == 404
    assert env == []


def test_refused_while_the_weekly_job_holds_the_lock_or_a_group_is_sending(env, monkeypatch):
    _enable(monkeypatch)
    lead = _lead()
    token = prep_lock.set_lock(True)["token"]
    r = _client().post(f"/api/outreach/leads/{lead}/live-audit")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "prep_running"
    prep_lock.set_lock(False, token)
    monkeypatch.setattr(app_module.outreach_runner, "progress", lambda: {"running": True})
    r = _client().post(f"/api/outreach/leads/{lead}/live-audit")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "batch_running"
    assert env == []


def test_api_key_and_loopback(env, monkeypatch):
    _enable(monkeypatch)
    lead = _lead()
    anon = TestClient(app_module.app, raise_server_exceptions=False)
    assert anon.post(f"/api/outreach/leads/{lead}/live-audit").status_code == 401
    assert anon.post("/api/outreach/live-audit/stop").status_code == 401
    # the prep key (the run's own key) can never reach these routes
    for method, path in (("POST", f"/api/outreach/leads/{lead}/live-audit"), ("GET", "/api/outreach/live-audit"),
                         ("POST", "/api/outreach/live-audit/stop"), ("GET", f"/api/outreach/leads/{lead}/live-audit")):
        assert not app_module._prep_key_allows(method, path)
    r = _client(PREP).post(f"/api/outreach/leads/{lead}/live-audit")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "prep_key_forbidden"
    assert len(app_module.PREP_KEY_ROUTES) == 8
    # without an API key (auth off) only this machine may start or stop a run
    monkeypatch.setattr(app_module.config, "API_KEY", "")
    r = anon.post(f"/api/outreach/leads/{lead}/live-audit")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "live_audit_loopback_only"
    assert env == []

    class Req:
        def __init__(self, host):
            self.client = type("C", (), {"host": host})()

    assert app_module._is_loopback(Req("127.0.0.1")) and app_module._is_loopback(Req("::1"))
    assert not app_module._is_loopback(Req("192.168.1.5")) and not app_module._is_loopback(Req("testclient"))


# ---------------------------------------------------------------- a run

def test_one_run_at_a_time_sets_no_sending_lock_and_stops(env, monkeypatch):
    _enable(monkeypatch)
    a, b = _lead(), _lead(instagram_handle="other", email="b@other.in")
    c = _client()
    r = c.post(f"/api/outreach/leads/{a}/live-audit")
    assert r.status_code == 200, r.text
    assert r.json()["run"]["state"] == "running" and r.json()["run"]["lead_id"] == a
    assert len(env) == 1 and not prep_lock.is_on()
    # no sending lock: the owner's controls stay usable while it runs
    assert c.post("/api/sending/weekly-cap", json={"cap": 20}).status_code != 423
    # one at a time
    r = c.post(f"/api/outreach/leads/{b}/live-audit")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "live_audit_running"
    assert len(env) == 1
    feed = c.get(f"/api/outreach/leads/{a}/live-audit").json()
    assert feed["run"]["state"] == "running" and feed["progress"][0]["step"] == "start"
    assert c.get(f"/api/outreach/leads/{b}/live-audit").json()["run"] is None
    # stop: killed, lock released, plain result
    r = c.post("/api/outreach/live-audit/stop")
    assert r.status_code == 200
    assert env[0].killed and not prep_lock.is_on()
    assert r.json()["run"]["state"] == "stopped" and r.json()["run"]["result"].startswith("Stopped by you.")
    assert c.post("/api/sending/weekly-cap", json={"cap": 20}).status_code != 423


def test_a_crash_releases_the_lock_and_says_why(env, monkeypatch):
    _enable(monkeypatch)
    lead = _lead()
    assert _client().post(f"/api/outreach/leads/{lead}/live-audit").status_code == 200
    live_audit._append(lead, "error", "Instagram showed a login wall.")
    env[0].finish(1)
    assert _wait(lambda: not live_audit.running())
    run = live_audit.current()
    assert run["state"] == "failed" and "login wall" in run["result"]
    assert not prep_lock.is_on()


def test_a_finished_run_reports_what_was_saved(env, monkeypatch):
    _enable(monkeypatch)
    lead = _lead()
    assert _client().post(f"/api/outreach/leads/{lead}/live-audit").status_code == 200
    from test_outreach_audits import _payload
    clean, problems = audits.validate_manual_audit(_payload(), lead=store.get_lead(lead))
    assert problems == []
    audits.save_manual_audit(lead, clean, auditor="Claude")
    env[0].finish(0)
    assert _wait(lambda: not live_audit.running())
    run = live_audit.current()
    assert run["state"] == "done" and run["result"] == "Audit saved: 3 findings, 0 screenshots."
    assert not prep_lock.is_on()
    assert live_audit.read_progress(lead)[-1]["step"] == "done"


def test_exit_zero_without_an_audit_is_a_failure(env, monkeypatch):
    _enable(monkeypatch)
    lead = _lead()
    assert _client().post(f"/api/outreach/leads/{lead}/live-audit").status_code == 200
    env[0].finish(0)
    assert _wait(lambda: not live_audit.running())
    assert live_audit.current()["state"] == "failed" and not prep_lock.is_on()


def test_a_popen_failure_releases_the_lock(env, monkeypatch):
    _enable(monkeypatch)

    def boom(cmd, **kw):
        raise OSError("cannot start")

    monkeypatch.setattr(live_audit, "popen", boom)
    with pytest.raises(OSError):
        live_audit.start(store.get_lead(_lead()))
    assert not prep_lock.is_on() and live_audit.current()["state"] == "failed"


def test_the_run_command_reuses_the_weekly_guards(env, monkeypatch):
    _enable(monkeypatch)
    lead = _lead()
    monkeypatch.setenv("OUTREACH_SMTP_PASSWORD", "smtp-secret")
    monkeypatch.setenv("API_KEY", "main-secret")
    assert _client().post(f"/api/outreach/leads/{lead}/live-audit").status_code == 200
    cmd, kwargs = env[0].cmd, env[0].kwargs
    assert "--strict-mcp-config" in cmd and "--no-chrome" in cmd and "-p" in cmd
    prompt = cmd[cmd.index("-p") + 1]
    assert f"SINGLE LEAD MODE for lead {lead}" in prompt and "Never send" in prompt
    for ch in '"&|<>^%':
        assert ch not in prompt, ch
    allowed = cmd[cmd.index("--allowedTools") + 1:cmd.index("--disallowedTools")]
    denied = cmd[cmd.index("--disallowedTools") + 1:]
    assert "mcp__playwright" in allowed and "Bash(python deploy/outreach_prep_client.py:*)" in allowed
    assert not any(a.startswith(("Write(data/weekly-prep/**", "Bash(curl")) for a in allowed)
    assert "Write(data/weekly-prep/live/**)" in denied and "Read(./.env)" in denied and "Grep" in denied
    mcp = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text(encoding="utf-8"))
    server = mcp["mcpServers"]["playwright"]
    assert "--blocked-origins" in server["args"] and "--headless" not in server["args"]
    child = kwargs["env"]
    assert child["LEAD_AUDIT_API_KEY"] == PREP and child["LIVE_AUDIT_LEAD_ID"] == str(lead)
    assert "OUTREACH_SMTP_PASSWORD" not in child and "API_KEY" not in child
    assert kwargs["stdin"] is not None and kwargs["cwd"] == live_audit.REPO


def test_chrome_mode_uses_the_extension_and_denies_risky_tools(env, monkeypatch):
    cmd = live_audit.build_command(7, "chrome", "cfg.json", "2026-11-23")
    allowed = cmd[cmd.index("--allowedTools") + 1:cmd.index("--disallowedTools")]
    denied = cmd[cmd.index("--disallowedTools") + 1:]
    assert "--chrome" in cmd and "mcp__claude-in-chrome" in allowed and "mcp__playwright" not in allowed
    for tool in ("javascript_tool", "form_input", "file_upload", "shortcuts_execute"):
        assert f"mcp__claude-in-chrome__{tool}" in denied
    monkeypatch.setattr(app_module.config, "LIVE_AUDIT_BROWSER", "firefox")
    assert live_audit.browser() == "playwright"


# ---------------------------------------------------------------- progress feed

def test_progress_feed_parsing_is_strict():
    text = "\n".join([
        json.dumps({"time": "2026-11-23 10:00:00", "step": "website", "text": "Opening glowco.in"}),
        "not json",
        json.dumps({"step": "Bad Step!", "text": "x"}),
        json.dumps({"step": "pages", "text": ""}),
        json.dumps(["a list"]),
        json.dumps({"step": "screenshot", "text": "Took the bio\nlink", "shot": "bio-marked.png"}),
        json.dumps({"step": "screenshot", "text": "Odd shot", "shot": "../../.env"}),
        json.dumps({"step": "audit", "text": "y" * 1000}),
    ])
    lines = live_audit.read_progress(1, text)
    assert [ln["step"] for ln in lines] == ["website", "screenshot", "screenshot", "audit"]
    assert lines[1] == {"time": "", "step": "screenshot", "text": "Took the bio link", "shot": "bio-marked.png"}
    assert "shot" not in lines[2]
    assert len(lines[3]["text"]) == live_audit.MAX_TEXT
    many = "\n".join(json.dumps({"step": "pages", "text": f"p{i}"}) for i in range(1000))
    assert len(live_audit.read_progress(1, many)) == live_audit.MAX_LINES


def _client_mod():
    spec = importlib.util.spec_from_file_location("outreach_prep_client", ROOT / "deploy" / "outreach_prep_client.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_client_progress_writes_only_the_started_leads_feed(tmp_path, monkeypatch):
    mod = _client_mod()
    monkeypatch.setattr(mod, "LIVE_DIR", str(tmp_path / "live"))
    path = mod.write_progress(5, "website", "Opening   the site", "home.png", env={"LIVE_AUDIT_LEAD_ID": "5"})
    line = json.loads(Path(path).read_text(encoding="utf-8").strip())
    assert line["step"] == "website" and line["text"] == "Opening the site" and line["shot"] == "home.png"
    assert Path(path).name == "5.jsonl"
    for args, env in (((6, "website", "x"), {"LIVE_AUDIT_LEAD_ID": "5"}),   # another lead
                      ((5, "website", "x"), {}),                             # not a live run
                      ((5, "Web Site", "x"), {"LIVE_AUDIT_LEAD_ID": "5"}),  # bad step
                      ((5, "website", "  "), {"LIVE_AUDIT_LEAD_ID": "5"})):
        with pytest.raises(SystemExit):
            mod.write_progress(*args, env=env)
    with pytest.raises(SystemExit):
        mod.write_progress(5, "website", "x", "../x.png", env={"LIVE_AUDIT_LEAD_ID": "5"})
    assert sorted(p.name for p in (tmp_path / "live").iterdir()) == ["5.jsonl"]
    # still no network route for it and still seven calls
    assert "progress" not in mod.ROUTES and len(mod.ROUTES) == 7


def test_prompt_has_the_single_lead_mode_and_the_website_checklist():
    prompt = (ROOT / "deploy" / "weekly-outreach-prompt.md").read_text(encoding="utf-8")
    assert "SINGLE LEAD MODE" in prompt and "Never queue" in prompt
    for word in ("sitemap", "tap to call", "WhatsApp", "form", "phone width", "Instagram"):
        assert word in prompt, word
    assert "CLIENT progress N" in prompt and "list" in prompt and "connected" in prompt


# ---------------------------------------------------------------- UI

def test_ui_has_the_button_feed_stop_and_plain_reasons():
    src = ROOT / "frontend" / "src"
    drawer = (src / "OutreachLeadDrawer.jsx").read_text(encoding="utf-8")
    live = (src / "LiveAuditPanel.jsx").read_text(encoding="utf-8")
    api = (src / "outreachApi.js").read_text(encoding="utf-8")
    assert "<LiveAuditPanel" in drawer
    assert "Audit with Claude" in live and "Now doing" in live and "Stop" in live
    assert "setInterval(" in live and "2000" in live and "clearInterval(" in live
    assert "problems" in live and "never sends" in live.lower()
    assert "dangerouslySetInnerHTML" not in live
    for path in ("/live-audit`", "/live-audit/stop`"):
        assert path in api


def test_live_audit_uses_sonnet_by_default_and_the_configured_model(env, monkeypatch):
    def model_of(cmd):
        return cmd[cmd.index("--model") + 1]

    monkeypatch.delattr(app_module.config, "PREP_CLAUDE_MODEL", raising=False)
    assert model_of(live_audit.build_command(7, "playwright", "cfg.json", "2026-11-23")) == "sonnet"
    monkeypatch.setattr(app_module.config, "PREP_CLAUDE_MODEL", "haiku", raising=False)
    assert model_of(live_audit.build_command(7, "playwright", "cfg.json", "2026-11-23")) == "haiku"
    monkeypatch.setattr(app_module.config, "PREP_CLAUDE_MODEL", "x; rm -rf", raising=False)
    assert model_of(live_audit.build_command(7, "chrome", "cfg.json", "2026-11-23")) == "sonnet"


def test_final_json_result_gives_error_text_and_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(live_audit, "LIVE_DIR", str(tmp_path))
    monkeypatch.setattr(live_audit, "USAGE_FILE", str(tmp_path / "usage.json"))
    import json as _json
    (tmp_path / "5.log").write_text(_json.dumps({
        "is_error": False, "num_turns": 40, "result": "done" + chr(10) + "ok",
        "usage": {"input_tokens": 3, "cache_creation_input_tokens": 1000,
                  "cache_read_input_tokens": 9000, "output_tokens": 500}}), encoding="utf-8")
    assert live_audit._log_tail(5) == "done ok"
    live_audit._record_usage(5)
    summary = live_audit.usage_summary()
    assert summary["typical_tokens"] == 10503 and summary["runs"] == 1


def test_usage_summary_is_empty_before_any_run(tmp_path, monkeypatch):
    monkeypatch.setattr(live_audit, "USAGE_FILE", str(tmp_path / "none.json"))
    assert live_audit.usage_summary() == {"runs": 0, "typical_tokens": None, "last_tokens": None}


def test_audit_browser_uses_a_saved_profile_not_a_throwaway_one(tmp_path, monkeypatch):
    monkeypatch.setattr(live_audit, "WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(live_audit, "PROFILE_DIR", str(tmp_path / "profile"))
    cfg = json.load(open(live_audit._write_mcp_config("playwright"), encoding="utf-8"))
    args = cfg["mcpServers"]["playwright"]["args"]
    assert "--isolated" not in args and "--headless" not in args
    assert args[args.index("--user-data-dir") + 1] == str(tmp_path / "profile")


def test_instagram_sign_in_window_opens_chrome_with_the_profile_and_never_during_a_run(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(live_audit, "PROFILE_DIR", str(tmp_path / "profile"))
    monkeypatch.setattr(live_audit, "_chrome_path", lambda: "chrome.exe")
    monkeypatch.setattr(live_audit, "popen", lambda cmd, **kw: started.append(cmd))
    monkeypatch.setattr(live_audit, "running", lambda: False)
    assert live_audit.open_instagram_login() == {"opened": True}
    assert f"--user-data-dir={tmp_path / 'profile'}" in started[0] and started[0][-1].endswith("/accounts/login/")
    monkeypatch.setattr(live_audit, "running", lambda: True)
    with pytest.raises(live_audit.LiveAuditError):
        live_audit.open_instagram_login()
