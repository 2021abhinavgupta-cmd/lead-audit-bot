#!/bin/sh
# Weekly outreach prep (Linux/Mac). Runs Claude Code headless (claude -p, Opus) with
# deploy/weekly-outreach-prompt.md: it audits the week's leads by hand in a browser
# and queues them for the owner. It never sends; the owner presses send in the app.
#
#   deploy/weekly-outreach-prep.sh              run once now
#   deploy/weekly-outreach-prep.sh --install    print the weekly cron line (Monday 07:00)
#   deploy/weekly-outreach-prep.sh --uninstall  remove that cron line
#
# Needs (see deploy/README.md): Claude Code logged in, python3 (or python), npx
# (Node.js) for the Playwright MCP, and LEAD_AUDIT_API_URL and LEAD_AUDIT_API_KEY in
# the environment (the server's OUTREACH_PREP_API_KEY, never the main key). Optional:
# WEEKLY_PREP_MAX_LEADS (default 30), WEEKLY_PREP_MAX_TURNS (default 400),
# WEEKLY_PREP_BROWSER_MCP (the MCP server name, default playwright),
# WEEKLY_PREP_BLOCKED_ORIGINS (more app origins for the browser to block).
#
# Guards around the run (deploy/README.md "Isolation"):
# - The prep lock (server side, the real guard): turned on with the prep key before
#   claude starts (deploy/prep_launcher.py lock on) and off when this script exits,
#   also on failure or Ctrl+C. While it is on the app refuses, for any key, every
#   route that sends or changes sending, cap or delivery state. It expires on its own
#   (OUTREACH_PREP_LOCK_HOURS, default 10). If it cannot be turned on, nothing runs.
# - claude runs with --strict-mcp-config and a generated MCP config listing only the
#   Playwright MCP with the app's own origins blocked: a soft layer (not a security
#   boundary, redirects are not covered). Run the job under a dedicated OS user for
#   the strongest isolation.
# First time: chmod +x deploy/weekly-outreach-prep.sh
cd "$(dirname "$0")/.." || exit 1
REPO="$(pwd)"
MARK="deploy/weekly-outreach-prep.sh"
CRON_LINE="0 7 * * 1 \"$REPO/$MARK\""

case "$1" in
  --install)
    echo "Add this line with 'crontab -e' (LEAD_AUDIT_API_URL and LEAD_AUDIT_API_KEY must be"
    echo "set at the top of the crontab, and claude must be on cron's PATH):"
    echo "$CRON_LINE"
    exit 0 ;;
  --uninstall)
    crontab -l 2>/dev/null | grep -v "$MARK" | crontab -
    echo "Removed any crontab line containing $MARK."
    exit 0 ;;
esac

if ! command -v claude >/dev/null 2>&1; then
  echo "claude is not on PATH. Install Claude Code and log in with 'claude login'." >&2
  exit 1
fi
for name in LEAD_AUDIT_API_URL LEAD_AUDIT_API_KEY; do
  eval "value=\${$name}"
  if [ -z "$value" ]; then
    echo "$name is not set (see deploy/README.md)." >&2
    exit 1
  fi
done
MAX="${WEEKLY_PREP_MAX_LEADS:-30}"
case "$MAX" in
  ''|*[!0-9]*) echo "WEEKLY_PREP_MAX_LEADS must be a whole number, got '$MAX'." >&2; exit 1 ;;
esac
TURNS="${WEEKLY_PREP_MAX_TURNS:-400}"
case "$TURNS" in
  ''|*[!0-9]*) echo "WEEKLY_PREP_MAX_TURNS must be a whole number, got '$TURNS'." >&2; exit 1 ;;
esac
BROWSER="${WEEKLY_PREP_BROWSER_MCP:-playwright}"
if command -v python3 >/dev/null 2>&1; then PY=python3
elif command -v python >/dev/null 2>&1; then PY=python
else echo "python3 is not on PATH (the prep client deploy/outreach_prep_client.py needs it)." >&2; exit 1
fi
CLIENT="$PY deploy/outreach_prep_client.py"
# Launcher only: the Claude run is never allowed to run this file.
LAUNCHER="deploy/prep_launcher.py"

TODAY="$(date +%Y-%m-%d)"
mkdir -p data/logs data/weekly-prep/work
LOG="data/logs/weekly-outreach-$TODAY.log"
MCP_CONFIG="$REPO/data/weekly-prep/work/mcp-config.json"

# Short single line prompt; the long instructions are in the prompt file.
PROMPT="Follow deploy/weekly-outreach-prompt.md exactly. Today is $TODAY. WEEKLY_PREP_MAX_LEADS = $MAX. Client command: $CLIENT"

echo "$(date) weekly outreach prep start (max $MAX leads, max $TURNS turns)" >> "$LOG"

# Only the Playwright MCP, the app's own origins blocked, output in data/weekly-prep/work.
if ! "$PY" "$LAUNCHER" mcp-config --out "$MCP_CONFIG" --name "$BROWSER" >> "$LOG" 2>&1; then
  echo "$(date) could not write the MCP config; the run did not start." >> "$LOG"
  exit 1
fi

# The prep lock: on before claude starts, off when this script exits (also on
# failure, Ctrl+C or kill). If the app refuses it, nothing runs.
LOCKED=0
release_lock() {
  if [ "$LOCKED" = 1 ]; then
    LOCKED=0
    "$PY" "$LAUNCHER" lock off >> "$LOG" 2>&1 \
      || echo "$(date) could not turn the prep lock off; it expires on its own." >> "$LOG"
  fi
}
trap release_lock EXIT
trap 'release_lock; exit 130' INT TERM HUP
if ! "$PY" "$LAUNCHER" lock on >> "$LOG" 2>&1; then
  echo "$(date) the app did not turn the prep lock on; the run did not start." >> "$LOG"
  exit 1
fi
LOCKED=1

# Permissions are never skipped: only these tools can run. The only shell command is
# the locked down API client (the browser can still load pages; the prep lock is what
# stops it sending).
claude -p "$PROMPT" --model opus --max-turns "$TURNS" --strict-mcp-config --mcp-config "$MCP_CONFIG" --allowedTools   "Read(docs/**)" "Read(deploy/weekly-outreach-prompt.md)" "Read(data/weekly-prep/**)"   "Write(data/weekly-prep/**)" "Edit(data/weekly-prep/**)"   "mcp__$BROWSER" "Bash(${CLIENT}:*)" >> "$LOG" 2>&1
CODE=$?
release_lock
echo "$(date) weekly outreach prep end (claude exit code $CODE). Summary: data/weekly-prep/$TODAY.md" >> "$LOG"
exit $CODE
