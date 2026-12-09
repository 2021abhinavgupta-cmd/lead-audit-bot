"""Locked down API client for the weekly outreach prep job (stdlib only).

The headless Claude Code run may only run this script (not curl), and this script
can only make the seven calls below. The key comes from the environment
(LEAD_AUDIT_API_KEY, which must be the server's OUTREACH_PREP_API_KEY), never
from argv, and is never printed. The server enforces the same seven calls for
that key, so this is a second lock, not the only one.

  meta                                   GET  /api/outreach/meta
  status                                 GET  /api/sending/status
  leads                                  GET  /api/outreach/leads
  get-audit ID                           GET  /api/outreach/leads/ID/audit
  put-audit ID FILE                      PUT  /api/outreach/leads/ID/audit (FILE is the audit JSON)
  upload-shot ID FILE [--caption T] [--finding N]
                                         POST /api/outreach/leads/ID/audit/screenshots
  queue ID                               POST /api/outreach/leads/ID/queue
  progress ID STEP TEXT [--shot NAME]    no network: append one line to the live
                                         "Audit with Claude" feed of lead ID,
                                         data/weekly-prep/live/ID.jsonl (only when
                                         the app started this run for that lead,
                                         LIVE_AUDIT_LEAD_ID; nothing else is written)

Prints the HTTP status on the first line and the response body after it. Exit
code 0 for a 2xx answer, 1 for any other, 2 for a usage or setup problem.
"""
import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

# The complete route table: (method, path template). Nothing else is reachable.
ROUTES = {
    "meta": ("GET", "/api/outreach/meta"),
    "status": ("GET", "/api/sending/status"),
    "leads": ("GET", "/api/outreach/leads"),
    "get-audit": ("GET", "/api/outreach/leads/{id}/audit"),
    "put-audit": ("PUT", "/api/outreach/leads/{id}/audit"),
    "upload-shot": ("POST", "/api/outreach/leads/{id}/audit/screenshots"),
    "queue": ("POST", "/api/outreach/leads/{id}/queue"),
}
MAX_FILE_BYTES = 6 * 1024 * 1024
LIVE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "weekly-prep", "live")
PROGRESS_STEP_RE = re.compile(r"^[a-z_]{1,24}$")
PROGRESS_SHOT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}$")
PROGRESS_MAX_TEXT = 300
PROGRESS_MAX_FILE = 512 * 1024
TIMEOUT_SECONDS = 120


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the key must only ever reach the configured URL."""

    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _fail(message: str, code: int = 2):
    print(message, file=sys.stderr)
    sys.exit(code)


def _setup() -> tuple[str, str]:
    base = (os.environ.get("LEAD_AUDIT_API_URL") or "").strip().rstrip("/")
    key = os.environ.get("LEAD_AUDIT_API_KEY") or ""
    if not base or not key:
        _fail("LEAD_AUDIT_API_URL and LEAD_AUDIT_API_KEY must be set.")
    if not base.startswith(("http://", "https://")):
        _fail("LEAD_AUDIT_API_URL must start with http:// or https://.")
    return base, key


def _allowed_roots() -> list[str]:
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    roots = [os.path.join(repo, "data", "weekly-prep")]
    extra = (os.environ.get("WEEKLY_PREP_SHOTS_DIR") or "").strip()
    if extra:
        roots.append(extra)
    return [os.path.realpath(r) for r in roots]


def _inside_allowed(path: str) -> bool:
    real = os.path.realpath(path)
    for root in _allowed_roots():
        try:
            if os.path.commonpath([real, root]) == root:
                return True
        except ValueError:  # different drives
            continue
    return False


def _read(path: str) -> bytes:
    if not _inside_allowed(path):
        _fail(f"Refused: {path} is outside data/weekly-prep/ (or WEEKLY_PREP_SHOTS_DIR). "
              "Only files in those folders can be sent.")
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            _fail(f"{path} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        _fail(f"Cannot read {path}: {e.strerror}")


def build_request(command: str, args, base: str) -> tuple[str, str, bytes | None]:
    """(method, url, body) for a command; only entries of ROUTES are possible."""
    method, template = ROUTES[command]
    path = template.format(id=getattr(args, "id", 0))
    body = None
    if command == "put-audit":
        raw = _read(args.file)
        try:
            json.loads(raw)
        except ValueError:
            _fail(f"{args.file} is not valid JSON.")
        body = raw
    elif command == "upload-shot":
        payload = {"filename": os.path.basename(args.file),
                   "caption": args.caption or "",
                   "content_base64": base64.b64encode(_read(args.file)).decode("ascii")}
        if args.finding is not None:
            payload["finding"] = args.finding
        body = json.dumps(payload).encode("utf-8")
    return method, base + path, body


def write_progress(lead_id: int, step: str, text: str, shot: str = "", env=None) -> str:
    """Append one JSON line (time, step, text, optional shot) to the live feed
    of this lead. Only the lead the app started this run for (env
    LIVE_AUDIT_LEAD_ID) and only data/weekly-prep/live/<id>.jsonl; no network."""
    env = os.environ if env is None else env
    expected = (env.get("LIVE_AUDIT_LEAD_ID") or "").strip()
    if not expected.isdigit() or int(expected) != int(lead_id):
        _fail("Refused: progress is only for the lead this live audit was started for.")
    if not PROGRESS_STEP_RE.fullmatch(step or ""):
        _fail("STEP must be a short word in lower case letters (for example website, instagram, audit).")
    text = " ".join(str(text or "").split())
    if not text:
        _fail("TEXT must not be empty.")
    if shot and not PROGRESS_SHOT_RE.fullmatch(shot):
        _fail("--shot must be a plain file name.")
    path = os.path.join(LIVE_DIR, f"{int(lead_id)}.jsonl")
    os.makedirs(LIVE_DIR, exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > PROGRESS_MAX_FILE:
        _fail("The progress feed is full.")
    line = {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), "step": step,
            "text": text[:PROGRESS_MAX_TEXT]}
    if shot:
        line["shot"] = shot
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")
    return path


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Weekly outreach prep API client (seven calls only).")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("meta", "status", "leads"):
        sub.add_parser(name)
    for name in ("get-audit", "queue"):
        sub.add_parser(name).add_argument("id", type=int)
    s = sub.add_parser("put-audit")
    s.add_argument("id", type=int)
    s.add_argument("file")
    s = sub.add_parser("upload-shot")
    s.add_argument("id", type=int)
    s.add_argument("file")
    s.add_argument("--caption", default="")
    s.add_argument("--finding", type=int, default=None)
    s = sub.add_parser("progress")
    s.add_argument("id", type=int)
    s.add_argument("step")
    s.add_argument("text", nargs="+")
    s.add_argument("--shot", default="")
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if getattr(args, "id", 1) < 1:
        _fail("ID must be 1 or more.")
    if args.command == "progress":
        write_progress(args.id, args.step, " ".join(args.text), args.shot)
        print("ok")
        return 0
    base, key = _setup()
    method, url, body = build_request(args.command, args, base)
    headers = {"X-API-Key": key, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with _OPENER.open(req, timeout=TIMEOUT_SECONDS) as resp:
            status, text = resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        _fail(f"Could not reach the app: {getattr(e, 'reason', e)}", 1)
    print(status)
    print(text)
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
