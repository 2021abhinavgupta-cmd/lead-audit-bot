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
- one run at a time: an in-process lock, and the prep lock itself (turning it
  on fails while the weekly job holds it), which is the cross-process lease;
- the prep lock is on for the whole run (every route that sends or changes
  sending state answers 423 for any key, also for a browser that loaded the
  app) and is turned off with its one time token, which stays in this
  process's memory only, when the run ends, crashes, times out or is stopped;
- the run gets a minimal environment (no SMTP, API or other secrets of this
  process), the deny rules of the weekly job, Write/Edit only under
  data/weekly-prep/work/, and never the progress files (only the client's
  `progress` command appends to data/weekly-prep/live/<lead id>.jsonl).

Browser (LIVE_AUDIT_BROWSER): "playwright" (default) is the weekly job's
Playwright MCP, headed (a visible window), with the app's own origins blocked.
"chrome" is the owner's own Chrome through the Claude in Chrome extension
(`claude --chrome`): best effort. It needs the extension connected and signed in
to the same claude.ai account, it shares the owner's logged in sessions, and
the blocked origins layer does not apply to it (the prep lock still does).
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
_token: str | None = None    # the prep lock token while it runs (memory only)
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
    cmd = [which("claude") or "claude", "-p", prompt, "--model", claude_model(), "--max-turns", turns,
           "--strict-mcp-config", "--mcp-config", mcp_config,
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
    assert "--headless" not in config_["mcpServers"]["playwright"].get("args", [])
    return out


def start(lead: dict, *, batch_running: bool = False, today: str | None = None) -> dict:
    """Start the live audit of one lead. Raises LiveAuditError (409/422) with a
    plain message when it cannot. Returns the run."""
    global _run, _proc, _token, _stop_requested
    problems = setup_problems()
    if problems:
        raise LiveAuditError(problems[0]["code"], problems[0]["message"])
    lead_id = int(lead["id"])
    if lead.get("archived_at"):
        raise LiveAuditError("lead_archived", "This lead is archived. Unarchive it first.")
    if lead.get("status") not in ("ready", "needs_research", "queued", "failed"):
        raise LiveAuditError("lead_in_sequence", "This lead is already being emailed (or finished), so it is not audited again.")
    if not (lead.get("instagram_handle") or "").strip():
        raise LiveAuditError("no_instagram", "This lead has no Instagram handle yet. Add it under Edit details first.")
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
        # The lease: fails (PrepLockError) when the weekly job holds the lock.
        try:
            lock = prep_lock.set_lock(True)
        except prep_lock.PrepLockError as e:
            raise LiveAuditError("prep_running", f"Could not lock sending for the audit: {e}")
        token = lock.get("token")
        if not token:
            raise LiveAuditError("prep_lock_failed", "The sending lock gave no token, so the audit did not start.")
        try:
            os.makedirs(LIVE_DIR, exist_ok=True)
            with open(progress_path(lead_id), "w", encoding="utf-8"):
                pass  # a fresh feed for this run
            _append(lead_id, "start", f"Starting Claude with the {'Chrome' if mode == 'chrome' else 'Playwright'} browser. "
                    "Sending is locked while it works.")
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
            prep_lock.set_lock(False, token)
            raise
    except BaseException as e:
        with _lock:
            _run.update(state="failed", ended_at=_now(),
                        result=getattr(e, "message", None) or f"Could not start: {type(e).__name__}: {e}")
        raise
    with _lock:
        _proc, _token = proc, token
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


def _log_tail(lead_id: int) -> str:
    try:
        with open(os.path.join(LIVE_DIR, f"{lead_id}.log"), encoding="utf-8", errors="replace") as fh:
            text = fh.read()[-2000:]
    except OSError:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[:MAX_TEXT]


def finish(proc, lead_id: int, code: int | None, *, timed_out: bool = False) -> dict:
    """Release the lock and record the result (always runs once per run)."""
    global _proc, _token
    with _lock:
        token, _token, _proc = _token, None, None
        stopped = _stop_requested
    released = True
    if token:
        try:
            prep_lock.set_lock(False, token)
        except Exception as e:  # it expires on its own (OUTREACH_PREP_LOCK_HOURS)
            released = False
            print(f"[LiveAudit] could not release the prep lock: {e}")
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
    if not released:
        result += " The sending lock could not be released; it ends on its own."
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
    """Kill the running audit; the watcher then releases the lock."""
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
    global _run, _proc, _token, _stop_requested
    with _lock:
        _run, _proc, _token, _stop_requested = None, None, None, False
