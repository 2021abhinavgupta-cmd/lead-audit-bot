# Updating the live link

One-time setup on the laptop that runs Docker:

1. Add to `.env` (or compose environment):
   `APP_BASE_URL=https://vidit-hppavilion.tailc74204.ts.net`
   `MAILING_ADDRESS=<company postal address>`
2. Update now: `git pull origin main` then `docker compose up -d --build`.
3. Auto-update after every push to main:
   - Windows: edit `$Repo` in `auto-update.ps1`, then in Task Scheduler create a task
     running `powershell -ExecutionPolicy Bypass -File <path>\deploy\auto-update.ps1`
     every 5 minutes.
   - Linux/Mac: `chmod +x deploy/auto-update.sh`, add the cron line shown inside it.

# Weekly outreach prep (headless Claude Code)

Owner decision D5: the weekly 20 to 30 leads are audited by hand by Claude (Opus) in a
real browser, not by the automatic audit. This job does that on the laptop server once
a week. It reads the weekly cap, picks on-target leads that have an Instagram handle,
were never emailed and have no manual audit, opens each website and **public**
Instagram profile, saves the audit and screenshots into the app, and queues the lead.
It never sends: it only prepares, and you review in the Outreach tab and press send.
The list of routes it may and may not call is in `deploy/weekly-outreach-prompt.md`.

Prerequisites on the laptop:

1. Claude Code installed and logged in (`claude login`, your subscription; no paid API
   key is used and the app's AI switch can stay off).
2. A browser MCP available to Claude Code, Playwright by default
   (`claude mcp add playwright -- npx @playwright/mcp@latest`). If yours is named
   differently, set `WEEKLY_PREP_BROWSER_MCP` to its server name.
3. User environment variables (Windows: `setx LEAD_AUDIT_API_URL "http://localhost:8000"`
   and `setx LEAD_AUDIT_API_KEY "<the app API key>"`, then open a new terminal):
   `LEAD_AUDIT_API_URL` and `LEAD_AUDIT_API_KEY`. Optional: `WEEKLY_PREP_MAX_LEADS`
   (default 30; the run also never plans more than the weekly cap remaining).

Run once by hand (check it before scheduling it):

- Windows: `powershell -ExecutionPolicy Bypass -File deploy\weekly-outreach-prep.ps1`
- Linux/Mac: `deploy/weekly-outreach-prep.sh`

Schedule it (opt-in, nothing is registered until you ask):

- Windows: `deploy\weekly-outreach-prep.ps1 -Install` registers the Task Scheduler task
  `LeadAuditWeeklyOutreachPrep`, Monday 07:00 local time (`-Day Friday -At 06:30` to
  change). It runs as you, so it sees your user environment variables and Claude login.
  Remove it with `-Uninstall`.
- Linux/Mac: `deploy/weekly-outreach-prep.sh --install` prints the cron line
  (`0 7 * * 1 ...`) to add with `crontab -e`; `--uninstall` removes it.

Where things land:

- Summary for the owner: `data/weekly-prep/<YYYY-MM-DD>.md` (audited leads with a one
  line observation, skipped leads and why, the Needs Research list, anything uncertain).
- Log of the run: `data/logs/weekly-outreach-<YYYY-MM-DD>.log`.
- The audited leads are in the Outreach tab, queued and ready for your review. The job
  never sends, never changes the cap or the pause switch, and never logs in to Instagram.

The run uses `claude -p` with `--model opus` and a restricted `--allowedTools` list
(the browser MCP, Read, Write under `data/weekly-prep/`, and Bash for `curl`, `printf`
and `base64` only). It never uses `--dangerously-skip-permissions`.
