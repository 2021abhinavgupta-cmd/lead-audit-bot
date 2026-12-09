"""Launcher-only helper for the weekly outreach prep job (stdlib only).

Run by deploy/weekly-outreach-prep.ps1 / .sh around the claude run, never by
the Claude run itself: the run's Bash permission covers only
deploy/outreach_prep_client.py, which has no prep lock call.

  lock on                  POST /api/outreach/prep-lock {"on": true} with the
                           prep key (LEAD_AUDIT_API_KEY). While it is on the app
                           refuses, for ANY key, every route that sends or
                           changes sending, cap or delivery state (423
                           prep_running); it expires on its own. Prints the one
                           time token on its own line, PREP_LOCK_TOKEN=<token>:
                           the launcher keeps it in a script variable (never in
                           the environment claude inherits, never on disk or in
                           the log) and drops that line from the log.
  lock off --token TOKEN   {"on": false, "token": TOKEN}: clearing a live lock
                           early needs that token, so the prep key alone (which
                           the Claude run has in its environment) cannot.
  mcp-config --out FILE [--name NAME]
                           write the effective MCP config for the run from
                           deploy/weekly-outreach-mcp.json: only the Playwright
                           MCP, its output folder data/weekly-prep/work and the
                           app's own origins blocked (--blocked-origins).
                           Blocking origins is a soft layer (Playwright MCP
                           says it is not a security boundary and does not
                           cover redirects); the prep lock is the server side
                           guard.

Exit code 0 on success, 1 when the app refused or could not be reached, 2 for
a usage or setup problem. The key is read from the environment and never
printed.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(REPO, "deploy", "weekly-outreach-mcp.json")
WORK_DIR = os.path.join(REPO, "data", "weekly-prep", "work")
# The app's own origins on the job's machine (docker-compose publishes 8000).
DEFAULT_BLOCKED_ORIGINS = ("http://localhost:8000", "http://127.0.0.1:8000")
TIMEOUT_SECONDS = 30


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the key must only ever reach the configured URL."""

    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _fail(message: str, code: int = 2):
    print(message, file=sys.stderr)
    sys.exit(code)


def origin_of(url: str) -> str:
    """scheme://host[:port] of a URL, lower case; "" when it has none."""
    parts = urllib.parse.urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme.lower()}://{host}{port}"


def blocked_origins(env=None) -> list[str]:
    """The default local origins, the LEAD_AUDIT_API_URL origin and any extra
    from WEEKLY_PREP_BLOCKED_ORIGINS (semicolon or comma separated, e.g. the
    public Tailscale Funnel URL), deduplicated, in order."""
    env = os.environ if env is None else env
    origins = list(DEFAULT_BLOCKED_ORIGINS)
    api = origin_of(env.get("LEAD_AUDIT_API_URL") or "")
    if api:
        origins.append(api)
    for raw in (env.get("WEEKLY_PREP_BLOCKED_ORIGINS") or "").replace(",", ";").split(";"):
        extra = origin_of(raw)
        if extra:
            origins.append(extra)
    seen = []
    for o in origins:
        if o not in seen:
            seen.append(o)
    return seen


def build_mcp_config(template: dict, name: str, origins: list[str], output_dir: str) -> dict:
    """Only the first server of the template, renamed to `name`, with its
    --output-dir and --blocked-origins set (any earlier values replaced)."""
    servers = (template or {}).get("mcpServers") or {}
    if not servers:
        raise ValueError("the MCP template lists no server")
    server = dict(next(iter(servers.values())))
    args, skip = [], False
    for arg in server.get("args") or []:
        if skip:
            skip = False
            continue
        if arg in ("--output-dir", "--blocked-origins"):
            skip = True
            continue
        if str(arg).startswith(("--output-dir=", "--blocked-origins=")):
            continue
        args.append(arg)
    args += ["--output-dir", output_dir, "--blocked-origins", ";".join(origins)]
    server["args"] = args
    return {"mcpServers": {name: server}}


def write_mcp_config(out: str, name: str, env=None) -> dict:
    with open(TEMPLATE, encoding="utf-8") as f:
        template = json.load(f)
    config = build_mcp_config(template, name, blocked_origins(env), WORK_DIR)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
    return config


TOKEN_PREFIX = "PREP_LOCK_TOKEN="


def set_lock(on: bool, env=None, token: str | None = None) -> int:
    env = os.environ if env is None else env
    base = (env.get("LEAD_AUDIT_API_URL") or "").strip().rstrip("/")
    key = env.get("LEAD_AUDIT_API_KEY") or ""
    if not base or not key:
        _fail("LEAD_AUDIT_API_URL and LEAD_AUDIT_API_KEY must be set.")
    if not base.startswith(("http://", "https://")):
        _fail("LEAD_AUDIT_API_URL must start with http:// or https://.")
    req = urllib.request.Request(
        base + "/api/outreach/prep-lock",
        data=json.dumps({"on": bool(on)} if on else {"on": False, "token": token or ""}).encode(),
        method="POST",
        headers={"X-API-Key": key, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with _OPENER.open(req, timeout=TIMEOUT_SECONDS) as resp:
            status, body = resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        print(f"prep lock {'on' if on else 'off'}: could not reach the app ({e})", file=sys.stderr)
        return 1
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    issued = data.pop("token", None) if isinstance(data, dict) else None
    # The response without the token (it is printed only on its own line below).
    print(f"prep lock {'on' if on else 'off'}: HTTP {status}")
    print(json.dumps(data) if data is not None else body[:500])
    if not 200 <= status < 300 or not isinstance(data, dict) or data.get("on") is not bool(on):
        return 1
    if on:
        if not issued:
            print("prep lock on: the app returned no token", file=sys.stderr)
            return 1
        print(TOKEN_PREFIX + issued)
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    lock = sub.add_parser("lock")
    lock.add_argument("state", choices=("on", "off"))
    lock.add_argument("--token", default="")
    mcp = sub.add_parser("mcp-config")
    mcp.add_argument("--out", required=True)
    mcp.add_argument("--name", default="playwright")
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "lock":
        return set_lock(args.state == "on", token=args.token)
    config = write_mcp_config(args.out, args.name)
    server = config["mcpServers"][args.name]
    print(f"MCP config written to {args.out}: {args.name} only, blocked origins "
          f"{server['args'][-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
