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
3. Python 3 on PATH (`python`; `python3` on Linux/Mac). The run talks to the app only
   through `deploy/outreach_prep_client.py` (standard library only), never curl.
4. A narrow API key for the job. Add `OUTREACH_PREP_API_KEY=<a new long random value>`
   to the app's `.env` and restart the app. That key is accepted on seven routes only
   (read meta, sending status and leads, read or save an audit, upload a screenshot,
   queue a lead) and every other route, including all sending routes, answers 403
   `prep_key_forbidden`. Leave it empty to disable it.
   The two keys must differ: if `OUTREACH_PREP_API_KEY` equals `API_KEY` the app prints a
   startup warning and `GET /api/sending/status` reports `prep_key_misconfigured: true`.
   `API_KEY` must also be set on the server for this job: with no main key the whole
   `/api` is open to any local page the browser visits, and the prep key limits nothing.
5. The browser must save screenshots inside `data/weekly-prep/work/` (for Playwright MCP
   add `--output-dir data/weekly-prep/work`), or set `WEEKLY_PREP_SHOTS_DIR` to the
   browser's output folder. The API client reads only files under `data/weekly-prep/`
   (and that folder) and refuses anything else.
6. User environment variables (Windows: `setx LEAD_AUDIT_API_URL "http://localhost:8000"`
   and `setx LEAD_AUDIT_API_KEY "<the OUTREACH_PREP_API_KEY value>"`, then open a new
   terminal). `LEAD_AUDIT_API_KEY` is the prep key, never the main `API_KEY`.
   Optional: `WEEKLY_PREP_MAX_LEADS` (default 30; the run also never plans more than the
   weekly cap remaining) and `WEEKLY_PREP_MAX_TURNS` (default 400, passed as
   `--max-turns`; the run writes its summary early when it runs low).

Isolation: the headless run also loads your own Claude Code settings and every other MCP
server you have configured. For the strongest lock, run the job under a dedicated OS
user whose Claude Code has only the browser MCP, or add `--strict-mcp-config --mcp-config
<file>` to the `claude` line in the scripts, with a file that lists only the browser server
(`deploy/weekly-outreach-mcp.json` is an example; the scripts do not use it by default).

Run once by hand (check it before scheduling it):

- Windows: `powershell -ExecutionPolicy Bypass -File deploy\weekly-outreach-prep.ps1`
- Linux/Mac: `chmod +x deploy/weekly-outreach-prep.sh` once, then `deploy/weekly-outreach-prep.sh`

Schedule it (opt-in, nothing is registered until you ask):

- Windows: `deploy\weekly-outreach-prep.ps1 -Install` registers the Task Scheduler task
  `LeadAuditWeeklyOutreachPrep`, Monday 07:00 local time (`-Day Friday -At 06:30` to
  change). It runs as you, so it sees your user environment variables and Claude login, but only
  while you are logged on (it starts late if the laptop was off at 07:00).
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
(the browser MCP, Read of `docs/`, the prompt file and `data/weekly-prep/`, Write and Edit
under `data/weekly-prep/`, and Bash for the API client only, no curl) and `--max-turns`.
It never skips permissions. Re-running is safe: leads that already have a manual audit
are skipped.
