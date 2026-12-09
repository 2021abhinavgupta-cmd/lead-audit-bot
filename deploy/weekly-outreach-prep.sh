#!/bin/sh
# Weekly outreach prep (Linux/Mac). Runs Claude Code headless (claude -p, Sonnet by default) with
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
# - Clearing the lock early needs the one time token "lock on" printed; this script
#   keeps it in an unexported variable, so a run that read the prep key cannot unlock.
# - --disallowedTools denies Grep, Glob and reads of .env files and the database.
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
MODEL="${PREP_CLAUDE_MODEL:-claude-sonnet-5-5}"
case "$MODEL" in
  *[!A-Za-z0-9._\[\]-]*) echo "PREP_CLAUDE_MODEL must be a model alias or name such as sonnet, got '$MODEL'." >&2; exit 1 ;;
esac
BROWSER="${WEEKLY_PREP_BROWSER_MCP:-playwright}"
if command -v python3 >/dev/null 2>&1; then PY=python3
elif command -v python >/dev/null 2>&1; then PY=python
else echo "python3 is not on PATH (the prep client deploy/outreach_prep_client.py needs it)." >&2; exit 1
fi
CLIENT="$PY deploy/outreach_prep_client.py"
# Draws the red marks on a screenshot before upload (Pillow, no network, data/ only).
ANNOTATE="$PY deploy/annotate_shot.py"
# Launcher only: the Claude run is never allowed to run this file.
LAUNCHER="deploy/prep_launcher.py"

TODAY="$(date +%Y-%m-%d)"
mkdir -p data/logs data/weekly-prep/work
LOG="data/logs/weekly-outreach-$TODAY.log"
MCP_CONFIG="$REPO/data/weekly-prep/work/mcp-config.json"

# Short single line prompt; the long instructions are in the prompt file.
PROMPT="Follow deploy/weekly-outreach-prompt.md exactly. Today is $TODAY. WEEKLY_PREP_MAX_LEADS = $MAX. Client command: $CLIENT. Annotate command: $ANNOTATE"

echo "$(date) weekly outreach prep start (max $MAX leads, max $TURNS turns)" >> "$LOG"

# Only the Playwright MCP, the app's own origins blocked, output in data/weekly-prep/work.
if ! "$PY" "$LAUNCHER" mcp-config --out "$MCP_CONFIG" --name "$BROWSER" >> "$LOG" 2>&1; then
  echo "$(date) could not write the MCP config; the run did not start." >> "$LOG"
  exit 1
fi

# The prep lock: on before claude starts, off when this script exits (also on
# failure, Ctrl+C or kill). If the app refuses it, nothing runs. The one time token
# that clears it early lives in a shell variable only: unset first so an inherited
# variable cannot carry it, never exported (claude does not inherit it), filtered
# out of the log, never written to disk.
unset LOCK_TOKEN LOCK_OUT
LOCKED=0
release_lock() {
  if [ "$LOCKED" = 1 ]; then
    LOCKED=0
    "$PY" "$LAUNCHER" lock off --token="$LOCK_TOKEN" >> "$LOG" 2>&1 \
      || echo "$(date) could not turn the prep lock off; it expires on its own." >> "$LOG"
  fi
}
trap release_lock EXIT
trap 'release_lock; exit 130' INT TERM HUP
LOCK_OUT=$("$PY" "$LAUNCHER" lock on 2>&1)
LOCK_RC=$?
printf '%s\n' "$LOCK_OUT" | grep -v '^PREP_LOCK_TOKEN=' >> "$LOG"
LOCK_TOKEN=$(printf '%s\n' "$LOCK_OUT" | sed -n 's/^PREP_LOCK_TOKEN=//p' | head -n 1)
unset LOCK_OUT
if [ "$LOCK_RC" != 0 ] || [ -z "$LOCK_TOKEN" ]; then
  echo "$(date) the app did not turn the prep lock on; the run did not start." >> "$LOG"
  exit 1
fi
LOCKED=1

# Permissions are never skipped: only these tools can run. The only shell commands are
# the locked down API client and the screenshot marker (no network, images inside
# data/ only); the browser can still load pages (the prep lock is what stops it
# sending). Deny rules win over every allow, including the default
# no-approval reads in the working directory: no Grep or Glob, no reading .env files
# or the database by the file tools or the read-only shell commands (gitignore-style
# Read rules as Claude Code documents them). A dedicated OS user that cannot read the
# repo .env is still the strongest guard.
claude -p "$PROMPT" --model "$MODEL" --effort medium --max-turns "$TURNS" --strict-mcp-config --mcp-config "$MCP_CONFIG" --setting-sources local --disable-slash-commands --allowedTools   "Read(docs/**)" "Read(deploy/weekly-outreach-prompt.md)" "Read(data/weekly-prep/**)"   "Write(data/weekly-prep/**)" "Edit(data/weekly-prep/**)"   "mcp__$BROWSER" "Bash(${CLIENT}:*)" "Bash(${ANNOTATE}:*)" \
  --disallowedTools "Grep" "Glob" "PowerShell" \
  "Read(./.env)" "Read(./.env.*)" "Read(**/.env)" "Read(**/.env.*)" \
  "Read(./data/*.db*)" "Read(./data/*.sqlite*)" \
  "Write(data/weekly-prep/live/**)" "Edit(data/weekly-prep/live/**)" \
  "Bash(cat *)" "Bash(head *)" "Bash(tail *)" "Bash(grep *)" "Bash(find *)" \
  "Bash(diff *)" "Bash(sed *)" "Bash(git *)" "Bash(echo *)" >> "$LOG" 2>&1
CODE=$?
release_lock
echo "$(date) weekly outreach prep end (claude exit code $CODE). Summary: data/weekly-prep/$TODAY.md" >> "$LOG"
exit $CODE
