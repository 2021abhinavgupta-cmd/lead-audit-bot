#!/bin/sh
# Weekly outreach prep (Linux/Mac). Runs Claude Code headless (claude -p, Opus) with
# deploy/weekly-outreach-prompt.md: it audits the week's leads by hand in a browser
# and queues them for the owner. It never sends; the owner presses send in the app.
#
#   deploy/weekly-outreach-prep.sh              run once now
#   deploy/weekly-outreach-prep.sh --install    print the weekly cron line (Monday 07:00)
#   deploy/weekly-outreach-prep.sh --uninstall  remove that cron line
#
# Needs (see deploy/README.md): Claude Code logged in, a browser MCP for Claude Code
# (Playwright by default), and LEAD_AUDIT_API_URL and LEAD_AUDIT_API_KEY in the
# environment. Optional: WEEKLY_PREP_MAX_LEADS (default 30), WEEKLY_PREP_BROWSER_MCP.
cd "$(dirname "$0")/.." || exit 1
REPO="$(pwd)"
MARK="deploy/weekly-outreach-prep.sh"
CRON_LINE="0 7 * * 1 $REPO/$MARK"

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
BROWSER="${WEEKLY_PREP_BROWSER_MCP:-playwright}"

TODAY="$(date +%Y-%m-%d)"
mkdir -p data/logs data/weekly-prep
LOG="data/logs/weekly-outreach-$TODAY.log"

PROMPT="$(cat deploy/weekly-outreach-prompt.md)

## Run parameters

Today is $TODAY. WEEKLY_PREP_MAX_LEADS = $MAX.
"

# Permissions are never skipped: only these tools can run. Bash is limited to
# curl (app API) plus printf and base64 (to build the screenshot upload body).
ALLOWED="Read,Write(data/weekly-prep/**),mcp__$BROWSER,Bash(curl:*),Bash(printf:*),Bash(base64:*)"

echo "$(date) weekly outreach prep start (max $MAX leads)" >> "$LOG"
claude -p "$PROMPT" --model opus --allowedTools "$ALLOWED" >> "$LOG" 2>&1
CODE=$?
echo "$(date) weekly outreach prep end (exit $CODE). Summary: data/weekly-prep/$TODAY.md" >> "$LOG"
exit $CODE
