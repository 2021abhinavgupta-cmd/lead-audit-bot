""""Audit with Claude": one live Claude Code audit of one lead, started from the app.

The owner presses a button on a lead; the machine that runs the app starts ONE
headless Claude Code run (the owner's own Claude Code login, no API key) with a
VISIBLE browser, so the owner can watch it open the website and the public
Instagram. It reuses the weekly prep job's machinery and every one of its
guards (deploy/weekly-outreach-prompt.md, deploy/outreach_prep_client.py,
deploy/prep_launcher.py's MCP config, the prep key and its route table, the
prep lock, the deny rules and --strict-mcp-config), in single lead mode: audit
that one lead, save it, stop. It never sends and never queues.

Guards, in order:
- off unless OUTREACH_LIVE_AUDIT=true; `claude` and `python` must be on PATH;
  the prep key must be set and differ from the main key (the run talks to the
  app only through the client with that key, so the server's 7 route table
  applies to it);
- one run at a time (an in-process lock), and it will not start while the
  weekly job's prep lock is on. It sets no sending lock of its own: the run's
  key can only read leads and save audits, so it cannot send (owner decision);
- the run gets a minimal environment (no SMTP, API or other secrets of this
  process), the deny rules of the weekly job, Write/Edit only under
  data/weekly-prep/work/, and never the progress files (only the client's
  `progress` command appends to data/weekly-prep/live/<lead id>.jsonl).

Browser (LIVE_AUDIT_BROWSER): "playwright" (default) is the weekly job's
Playwright MCP, headed (a visible window), with the app's own origins blocked.
"chrome" is the owner's own Chrome through the Claude in Chrome extension
(`claude --chrome`): best effort. It needs the extension connected and signed in
to the same claude.ai account, it shares the owner's logged in sessions, and
the blocked origins layer does not apply to it (the key's route limits still apply).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import config
from emailer import prep_lock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE_DIR = os.path.join(REPO, "data", "weekly-prep", "live")
WORK_DIR = os.path.join(REPO, "data", "weekly-prep", "work")
# The audit browser's saved sign in (the owner signs in to a spare Instagram
# account once; the app and Claude never see the password).
PROFILE_DIR = os.path.join(REPO, "data", "live-audit-profile")
CLIENT = "python deploy/outreach_prep_client.py"
ANNOTATE = "python deploy/annotate_shot.py"
BROWSERS = ("playwright", "chrome")
MAX_LINES = 400          # progress lines kept when reading a feed
MAX_TEXT = 300           # characters of one progress line's text
_STEP_RE = re.compile(r"^[a-z_]{1,24}$")
_SHOT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}$")

# The weekly job's deny list (deploy/weekly-outreach-prep.ps1), plus the
# progress files: only the client's `progress` command may append to them.
DENIED = [
    "Grep", "Glob", "PowerShell", "WebFetch", "WebSearch",
    "Read(./.env)", "Read(./.env.*)", "Read(**/.env)", "Read(**/.env.*)",
    "Read(./data/*.db*)", "Read(./data/*.sqlite*)",
    "Write(data/weekly-prep/live/**)", "Edit(data/weekly-prep/live/**)",
    "Bash(cat *)", "Bash(head *)", "Bash(tail *)", "Bash(grep *)", "Bash(find *)",
    "Bash(diff *)", "Bash(sed *)", "Bash(git *)", "Bash(echo *)", "Bash(curl *)",
]
# Chrome tools that could act beyond reading a public page: none of them.
CHROME_DENIED = [
    "mcp__claude-in-chrome__javascript_tool", "mcp__claude-in-chrome__form_input",
    "mcp__claude-in-chrome__file_upload", "mcp__claude-in-chrome__upload_image",
    "mcp__claude-in-chrome__shortcuts_execute", "mcp__claude-in-chrome__shortcuts_list",
    "mcp__claude-in-chrome__gif_creator", "mcp__claude-in-chrome__read_network_requests",
]
# Only these variables reach the run (it needs the login and PATH, not this
# process's secrets).
_ENV_KEEP = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "USERNAME", "USER", "LANG", "LC_ALL", "DISPLAY", "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR", "CLAUDE_CONFIG_DIR", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
)


class LiveAuditError(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

    @property
    def detail(self) -> dict:
        return {"code": self.code, "message": self.message}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- settings

def enabled() -> bool:
    return bool(getattr(config, "OUTREACH_LIVE_AUDIT", False))


def claude_model() -> str:
    """The model alias for every Claude run (config.PREP_CLAUDE_MODEL, default
    sonnet). Anything that is not a plain alias or name falls back to sonnet."""
    value = str(getattr(config, "PREP_CLAUDE_MODEL", "sonnet") or "sonnet").strip()
    return value if re.fullmatch(r"[A-Za-z0-9._\[\]-]{1,60}", value) else "sonnet"


def claude_effort() -> str:
    value = str(getattr(config, "PREP_CLAUDE_EFFORT", "medium") or "medium").strip().lower()
    return value if value in ("low", "medium", "high") else "medium"


def browser() -> str:
    value = str(getattr(config, "LIVE_AUDIT_BROWSER", "playwright") or "playwright").strip().lower()
    return value if value in BROWSERS else "playwright"


def app_url() -> str:
    return (str(getattr(config, "LIVE_AUDIT_APP_URL", "") or "").strip().rstrip("/")
            or "http://127.0.0.1:8000")


def max_minutes() -> int:
    try:
        return max(5, int(getattr(config, "LIVE_AUDIT_MAX_MINUTES", 30) or 30))
    except (TypeError, ValueError):
        return 30


# Seams for tests (no real claude run in tests).
which = shutil.which
popen = subprocess.Popen


def setup_problems() -> list[dict]:
    """Every reason a run cannot start on this machine (empty = it can)."""
    out = []
    if not enabled():
        out.append({"code": "live_audit_disabled", "message":
                    "Audit with Claude is switched off. Set OUTREACH_LIVE_AUDIT=true on the computer that runs "
                    "the app (it must be the one with Claude Code logged in) and restart the app."})
        return out
    if not which("claude"):
        out.append({"code": "claude_missing", "message":
                    "Claude Code (the claude command) is not installed on the computer that runs the app, "
                    "or not on its PATH. Install it and log in with 'claude login'."})
    if not which("python"):
        out.append({"code": "python_missing", "message":
                    "The python command is not on PATH on the computer that runs the app (the audit's "
                    "helper scripts need it)."})
    prep = getattr(config, "OUTREACH_PREP_API_KEY", "") or ""
    if not prep or prep == (getattr(config, "API_KEY", "") or ""):
        out.append({"code": "prep_key_missing", "message":
                    "OUTREACH_PREP_API_KEY is not set (or equals API_KEY). The audit talks to the app only with "
                    "that limited key, which can read leads and save audits but never send."})
    if browser() == "playwright" and not which("npx"):
        out.append({"code": "npx_missing", "message":
                    "npx (Node.js) is not on PATH: the Playwright browser for the audit needs it."})
    return out


# ---------------------------------------------------------------- progress feed

def progress_path(lead_id: int) -> str:
    return os.path.join(LIVE_DIR, f"{int(lead_id)}.jsonl")


def clean_line(raw) -> dict | None:
    """One progress line (a JSON object) cleaned for display, else None."""
    if not isinstance(raw, dict):
        return None
    step = str(raw.get("step") or "")
    text = str(raw.get("text") or "").replace("\r", " ").replace("\n", " ").strip()
    if not _STEP_RE.fullmatch(step) or not text:
        return None
    line = {"time": str(raw.get("time") or "")[:25], "step": step, "text": text[:MAX_TEXT]}
    shot = str(raw.get("shot") or "")
    if shot and _SHOT_RE.fullmatch(shot):
        line["shot"] = shot
    return line


def read_progress(lead_id: int, text: str | None = None) -> list[dict]:
    """The lead's progress feed: valid lines only, the last MAX_LINES."""
    if text is None:
        try:
            with open(progress_path(lead_id), encoding="utf-8", errors="replace") as fh:
                text = fh.read()[-400_000:]
        except OSError:
            return []
    lines = []
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            item = clean_line(json.loads(raw))
        except ValueError:
            continue
        if item:
            lines.append(item)
    return lines[-MAX_LINES:]


def _append(lead_id: int, step: str, text: str) -> None:
    os.makedirs(LIVE_DIR, exist_ok=True)
    with open(progress_path(lead_id), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"time": _now(), "step": step, "text": text[:MAX_TEXT]}) + "\n")


# ---------------------------------------------------------------- the run

_lock = threading.Lock()
_run: dict | None = None     # the current or last run (public fields only)
_proc = None                 # the claude process while it runs
_stop_requested = False


def _public(run: dict | None) -> dict | None:
    return dict(run) if run else None


def current() -> dict | None:
    with _lock:
        return _public(_run)


def running() -> bool:
    with _lock:
        return bool(_run and _run.get("state") == "running")


def build_command(lead_id: int, mode: str, mcp_config: str, today: str) -> list[str]:
    """The claude argv for a single lead run (no shell). The prompt is one line
    with no quotes or shell characters so it survives claude.cmd on Windows."""
    prompt = (f"Follow deploy/weekly-outreach-prompt.md exactly in SINGLE LEAD MODE for lead {int(lead_id)}. "
              f"Today is {today}. Browser: {mode}. Client command: {CLIENT}. Annotate command: {ANNOTATE}. "
              "Audit only that lead, then stop. Never send and never queue.")
    allowed = ["Read(docs/**)", "Read(deploy/weekly-outreach-prompt.md)", "Read(data/weekly-prep/work/**)",
               "Write(data/weekly-prep/work/**)", "Edit(data/weekly-prep/work/**)",
               f"Bash({CLIENT}:*)", f"Bash({ANNOTATE}:*)"]
    denied = list(DENIED)
    if mode == "chrome":
        allowed.append("mcp__claude-in-chrome")
        denied += CHROME_DENIED
    else:
        allowed.append("mcp__playwright")
    turns = str(int(getattr(config, "LIVE_AUDIT_MAX_TURNS", 120) or 120))
    cmd = [which("claude") or "claude", "-p", prompt, "--model", claude_model(), "--effort", claude_effort(), "--max-turns", turns,
           "--strict-mcp-config", "--mcp-config", mcp_config,
           # Startup context: your plugins, skills and hooks add ~160k tokens, which
           # overflows Sonnet. Only project-local settings load (about 20k).
           "--setting-sources", "local", "--disable-slash-commands",
           # One JSON result at the end: its token counts feed the usage estimate.
           "--output-format", "json",
           "--allowedTools", *allowed, "--disallowedTools", *denied]
    cmd.append("--chrome" if mode == "chrome" else "--no-chrome")
    return cmd


def child_env(lead_id: int) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_KEEP}
    env.update({"LEAD_AUDIT_API_URL": app_url(), "LEAD_AUDIT_API_KEY": config.OUTREACH_PREP_API_KEY,
                "LIVE_AUDIT_LEAD_ID": str(int(lead_id)), "PYTHONIOENCODING": "utf-8"})
    return env


def _write_mcp_config(mode: str) -> str:
    """The run's MCP config: the weekly job's Playwright MCP (headed, app
    origins blocked) or, for chrome, no MCP server at all (--chrome adds the
    Chrome extension's tools)."""
    os.makedirs(WORK_DIR, exist_ok=True)
    out = os.path.join(WORK_DIR, "live-mcp-config.json")
    if mode == "chrome":
        with open(out, "w", encoding="utf-8") as fh:
            json.dump({"mcpServers": {}}, fh)
        return out
    sys.path.insert(0, os.path.join(REPO, "deploy"))
    try:
        import prep_launcher  # deploy/prep_launcher.py: the same config the weekly job uses
    finally:
        sys.path.pop(0)
    env = dict(os.environ, LEAD_AUDIT_API_URL=app_url())
    config_ = prep_launcher.write_mcp_config(out, "playwright", env)
    # headed on purpose: the owner watches it (the template has no --headless)
    args = config_["mcpServers"]["playwright"].get("args", [])
    assert "--headless" not in args
    # A saved profile instead of a throwaway one, so the owner's one time
    # Instagram sign in is still there on the next audit.
    args = [a for a in args if a != "--isolated"] + ["--user-data-dir", PROFILE_DIR]
    config_["mcpServers"]["playwright"]["args"] = args
    os.makedirs(PROFILE_DIR, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(config_, fh, indent=2)
    return out


def _chrome_path() -> str | None:
    for cand in (which("chrome"), which("google-chrome"), which("chromium"),
                 r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                 r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                 "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if cand and os.path.exists(cand):
            return cand
    return None


def open_instagram_login() -> dict:
    """Open a normal Chrome window on Instagram's sign in page with the audit
    browser's saved profile, so the owner signs in once. Nothing is typed by
    the app. Refused while an audit is running (the profile is in use)."""
    if running():
        raise LiveAuditError("live_audit_running", "An audit is running right now. Wait for it to finish, then sign in.")
    chrome = _chrome_path()
    if not chrome:
        raise LiveAuditError("chrome_missing", "Google Chrome was not found on this computer.")
    os.makedirs(PROFILE_DIR, exist_ok=True)
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    popen([chrome, f"--user-data-dir={PROFILE_DIR}", "--no-first-run", "--no-default-browser-check",
           "https://www.instagram.com/accounts/login/"], **kwargs)
    return {"opened": True}


def has_saved_login() -> bool:
    """True once the profile holds cookies (the owner has signed in at some point)."""
    for rel in (("Default", "Network", "Cookies"), ("Default", "Cookies")):
        path = os.path.join(PROFILE_DIR, *rel)
        try:
            if os.path.getsize(path) > 0:
                return True
        except OSError:
            continue
    return False


def start(lead: dict, *, batch_running: bool = False, today: str | None = None) -> dict:
    """Start the live audit of one lead. Raises LiveAuditError (409/422) with a
    plain message when it cannot. Returns the run."""
    global _run, _proc, _stop_requested
    problems = setup_problems()
    if problems:
        raise LiveAuditError(problems[0]["code"], problems[0]["message"])
    lead_id = int(lead["id"])
    if lead.get("archived_at"):
        raise LiveAuditError("lead_archived", "This lead is archived. Unarchive it first.")
    if lead.get("status") not in ("ready", "needs_research", "queued", "failed"):
        raise LiveAuditError("lead_in_sequence", "This lead is already being emailed (or finished), so it is not audited again.")
    if (not (lead.get("instagram_handle") or "").strip() and not (lead.get("website") or "").strip()
            and not (lead.get("company") or "").strip()):
        raise LiveAuditError("no_instagram", "This lead has no company name, website or Instagram handle yet. Add one under Edit details first.")
    if batch_running:
        raise LiveAuditError("batch_running", "A send group is going out right now. Start the audit when it has finished.")
    if prep_lock.is_on():
        raise LiveAuditError("prep_running", "The weekly prep job (or another audit) is running. Wait for it to finish.")
    with _lock:
        if _run and _run.get("state") == "running":
            raise LiveAuditError("live_audit_running",
                                 f"Claude is already auditing lead {_run['lead_id']}. One audit at a time: wait or press Stop.")
        _run = {"lead_id": lead_id, "state": "starting", "browser": browser(), "started_at": _now(),
                "ended_at": None, "result": "", "company": lead.get("company") or ""}
        _stop_requested = False
    try:
        mode = browser()
        mcp = _write_mcp_config(mode)
        try:
            os.makedirs(LIVE_DIR, exist_ok=True)
            with open(progress_path(lead_id), "w", encoding="utf-8"):
                pass  # a fresh feed for this run
            _append(lead_id, "start", f"Starting Claude ({claude_model()}, {claude_effort()} effort) with the "
                    f"{'Chrome' if mode == 'chrome' else 'Playwright'} browser.")
            log = open(os.path.join(LIVE_DIR, f"{lead_id}.log"), "w", encoding="utf-8", errors="replace")
            kwargs = {"cwd": REPO, "env": child_env(lead_id), "stdout": log, "stderr": subprocess.STDOUT,
                      "stdin": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            today = today or datetime.now().date().isoformat()
            proc = popen(build_command(lead_id, mode, mcp, today), **kwargs)
        except BaseException:
            raise
    except BaseException as e:
        with _lock:
            _run.update(state="failed", ended_at=_now(),
                        result=getattr(e, "message", None) or f"Could not start: {type(e).__name__}: {e}")
        raise
    with _lock:
        _proc = proc
        _run["state"] = "running"
        run = _public(_run)
    threading.Thread(target=_watch, args=(proc, lead_id, log), daemon=True, name=f"live-audit-{lead_id}").start()
    return run


def _kill(proc) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=30)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _summary(lead_id: int) -> str:
    """'Audit saved: 5 findings, 3 screenshots' from the stored audit, or ''."""
    try:
        from outreach import audits
        manual = audits.get_audits(lead_id).get("manual")
    except Exception:
        return ""
    if not manual:
        return ""
    f, s = len(manual.get("findings") or []), len(manual.get("screenshots") or [])
    return f"Audit saved: {f} finding{'' if f == 1 else 's'}, {s} screenshot{'' if s == 1 else 's'}."


def _read_log(lead_id: int) -> str:
    try:
        with open(os.path.join(LIVE_DIR, f"{lead_id}.log"), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _result_json(lead_id: int) -> dict | None:
    """Claude's final JSON result (--output-format json), or None."""
    text = _read_log(lead_id).strip()
    for chunk in (text, text.splitlines()[-1] if text else ""):
        try:
            data = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _log_tail(lead_id: int) -> str:
    data = _result_json(lead_id)
    if data is not None:
        return " ".join(str(data.get("result") or "").split())[:MAX_TEXT]
    text = _read_log(lead_id)[-2000:]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[:MAX_TEXT]


USAGE_FILE = os.path.join(LIVE_DIR, "usage.json")
_account_cache: dict = {"at": 0.0, "value": None}


def _record_usage(lead_id: int) -> None:
    """Keep the real token count of each finished run (the last 20), so the app
    can say what an audit typically costs."""
    data = _result_json(lead_id)
    usage = (data or {}).get("usage")
    if not isinstance(usage, dict):
        return
    total = sum(int(usage.get(k) or 0) for k in
                ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
    try:
        with open(USAGE_FILE, encoding="utf-8") as fh:
            runs = json.load(fh)
        runs = runs if isinstance(runs, list) else []
    except (OSError, ValueError):
        runs = []
    runs.append({"at": _now(), "lead_id": lead_id, "tokens": total, "turns": int(data.get("num_turns") or 0),
                 "output_tokens": int(usage.get("output_tokens") or 0),
                 "ended_early": bool(data.get("is_error"))})
    try:
        with open(USAGE_FILE, "w", encoding="utf-8") as fh:
            json.dump(runs[-20:], fh)
    except OSError as e:
        print(f"[LiveAudit] could not save usage: {e}")


def usage_summary() -> dict:
    """{"runs": N, "typical_tokens": median of finished audits or None}."""
    try:
        with open(USAGE_FILE, encoding="utf-8") as fh:
            runs = json.load(fh)
    except (OSError, ValueError):
        runs = []
    done = sorted(r["tokens"] for r in runs if isinstance(r, dict) and not r.get("ended_early") and r.get("tokens"))
    return {"runs": len(done), "typical_tokens": done[len(done) // 2] if done else None,
            "last_tokens": runs[-1]["tokens"] if runs and isinstance(runs[-1], dict) else None}


def account() -> dict:
    """Which Claude login the audit uses ('claude auth status'; cached 5 minutes)."""
    now = time.monotonic()
    if _account_cache["value"] is not None and now - _account_cache["at"] < 300:
        return _account_cache["value"]
    value = {"email": "", "plan": "", "logged_in": False}
    try:
        out = subprocess.run([which("claude") or "claude", "auth", "status"], capture_output=True, text=True,
                             timeout=15, stdin=subprocess.DEVNULL)
        data = json.loads(out.stdout)
        value = {"email": str(data.get("email") or ""), "plan": str(data.get("subscriptionType") or ""),
                 "logged_in": bool(data.get("loggedIn"))}
    except Exception:  # noqa: BLE001  (claude missing or odd output: show nothing rather than guess)
        pass
    _account_cache.update(at=now, value=value)
    return value


def finish(proc, lead_id: int, code: int | None, *, timed_out: bool = False) -> dict:
    """Record the result (always runs once per run)."""
    global _proc
    with _lock:
        _proc = None
        stopped = _stop_requested
    _record_usage(lead_id)
    saved = _summary(lead_id)
    feed = read_progress(lead_id)
    last_error = next((ln["text"] for ln in reversed(feed) if ln["step"] == "error"), "")
    if stopped:
        state, result = "stopped", "Stopped by you." + (f" {saved}" if saved else " Nothing was saved.")
    elif timed_out:
        state, result = "failed", f"Stopped after {max_minutes()} minutes (the time limit)." + (f" {saved}" if saved else "")
    elif code == 0 and saved and not last_error:
        state, result = "done", saved
    else:
        reason = last_error or _log_tail(lead_id) or f"Claude exited with code {code}."
        state, result = "failed", f"The audit did not finish: {reason}" + (f" {saved}" if saved else "")
    _append(lead_id, "done" if state == "done" else "error" if state == "failed" else "stopped", result)
    with _lock:
        if _run and _run.get("lead_id") == lead_id:
            _run.update(state=state, ended_at=_now(), result=result, exit_code=code)
        return _public(_run)


def _watch(proc, lead_id: int, log) -> None:
    deadline = time.monotonic() + max_minutes() * 60
    timed_out = False
    try:
        while proc.poll() is None:
            if time.monotonic() > deadline:
                timed_out = True
                _kill(proc)
                break
            time.sleep(1)
        try:
            code = proc.wait(timeout=30)
        except Exception:
            code = None
    except Exception:
        code = None
    finally:
        try:
            log.close()
        except Exception:
            pass
    finish(proc, lead_id, code, timed_out=timed_out)


def stop() -> dict | None:
    """Kill the running audit; the watcher then records the result."""
    global _stop_requested
    with _lock:
        proc = _proc
        if not (_run and _run.get("state") == "running" and proc is not None):
            return _public(_run)
        _stop_requested = True
    _kill(proc)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        with _lock:
            if _run.get("state") != "running":
                return _public(_run)
        time.sleep(0.2)
    return current()


def reset_for_tests() -> None:
    global _run, _proc, _stop_requested
    with _lock:
        _run, _proc, _stop_requested = None, None, False
