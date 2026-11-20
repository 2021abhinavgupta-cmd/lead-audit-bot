#!/bin/sh
# Weekly outreach prep (Linux/Mac). Runs Claude Code headless (claude -p, Opus) with
# deploy/weekly-outreach-prompt.md: it audits the week's leads by hand in a browser
# and queues them for the owner. It never sends; the owner presses send in the app.
#
#   deploy/weekly-outreach-prep.sh              run once now
#   deploy/weekly-outreach-prep.sh --install    print the weekly cron line (Monday 07:00)
#   deploy/weekly-outreach-prep.sh --uninstall  remove that cron line
#
# Needs (see deploy/README.md): Claude Code logged in, python3 (or python), a browser
# MCP for Claude Code (Playwright by default), and LEAD_AUDIT_API_URL and
# LEAD_AUDIT_API_KEY in the environment (the server's OUTREACH_PREP_API_KEY, never the
# main key). Optional: WEEKLY_PREP_MAX_LEADS (default 30), WEEKLY_PREP_MAX_TURNS
# (default 400), WEEKLY_PREP_BROWSER_MCP (default playwright).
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

TODAY="$(date +%Y-%m-%d)"
mkdir -p data/logs data/weekly-prep/work
LOG="data/logs/weekly-outreach-$TODAY.log"

# Short single line prompt; the long instructions are in the prompt file.
PROMPT="Follow deploy/weekly-outreach-prompt.md exactly. Today is $TODAY. WEEKLY_PREP_MAX_LEADS = $MAX. Client command: $CLIENT"

# Permissions are never skipped: only these tools can run. The only shell command is
# the locked down API client.
echo "$(date) weekly outreach prep start (max $MAX leads, max $TURNS turns)" >> "$LOG"
claude -p "$PROMPT" --model opus --max-turns "$TURNS" --allowedTools   "Read(docs/**)" "Read(deploy/weekly-outreach-prompt.md)" "Read(data/weekly-prep/**)"   "Write(data/weekly-prep/**)" "Edit(data/weekly-prep/**)"   "mcp__$BROWSER" "Bash(${CLIENT}:*)" >> "$LOG" 2>&1
CODE=$?
echo "$(date) weekly outreach prep end (claude exit code $CODE). Summary: data/weekly-prep/$TODAY.md" >> "$LOG"
exit $CODE
