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

Owner decision D5: the weekly 20 to 30 leads are audited by hand by Claude (Sonnet by default, see `PREP_CLAUDE_MODEL`) in a
real browser, not by the automatic audit. This job does that on the laptop server once
a week. It reads the weekly cap, picks on-target leads that have an Instagram handle,
were never emailed and have no manual audit, opens each website and **public**
Instagram profile, saves the audit and screenshots into the app, and queues the lead.
It never sends: it only prepares, and you review in the Outreach tab and press send.
The list of routes it may and may not call is in `deploy/weekly-outreach-prompt.md`.

Prerequisites on the laptop:

1. Claude Code installed and logged in (`claude login`, your subscription; no paid API
   key is used and the app's AI switch can stay off).
2. Node.js (`npx`) for the Playwright MCP. The scripts do not use your own MCP
   setup: every run starts `claude` with `--strict-mcp-config --mcp-config <file>`,
   where the file is generated at launch into `data/weekly-prep/work/mcp-config.json`
   from `deploy/weekly-outreach-mcp.json` by `deploy/prep_launcher.py mcp-config`. It
   lists only the Playwright MCP (`npx @playwright/mcp@latest --isolated`), with
   `--output-dir data/weekly-prep/work` (absolute path) and `--blocked-origins` set to
   the app's own origins: `http://localhost:8000`, `http://127.0.0.1:8000`, the origin
   of `LEAD_AUDIT_API_URL`, plus any in `WEEKLY_PREP_BLOCKED_ORIGINS` (semicolon
   separated; add the public Tailscale Funnel URL here). `WEEKLY_PREP_BROWSER_MCP`
   only renames that server (default `playwright`).
3. Python 3 on PATH (`python`; `python3` on Linux/Mac). The run talks to the app only
   through `deploy/outreach_prep_client.py` (standard library only), never curl.
4. A narrow API key for the job. Add `OUTREACH_PREP_API_KEY=<a new long random value>`
   to the app's `.env` and restart the app. That key is accepted on eight routes only
   (read meta, sending status and leads, read or save an audit, upload a screenshot,
   queue a lead, and the prep lock below) and every other route, including all sending
   routes, answers 403 `prep_key_forbidden`. The Claude run's client
   (`deploy/outreach_prep_client.py`) can make only the first seven calls; only the
   launcher scripts set the prep lock. Leave it empty to disable it.
   The two keys must differ: if `OUTREACH_PREP_API_KEY` equals `API_KEY` the app prints a
   startup warning and `GET /api/sending/status` reports `prep_key_misconfigured: true`.
   `API_KEY` must also be set on the server for this job: with no main key the whole
   `/api` is open to any local page the browser visits, and the prep key limits nothing.
5. The browser saves screenshots inside `data/weekly-prep/work/` (the generated MCP
   config sets `--output-dir`), or set `WEEKLY_PREP_SHOTS_DIR` to the browser's output
   folder. The API client reads only files under `data/weekly-prep/`
   (and that folder) and refuses anything else.
   Before uploading, the run marks what each screenshot points at with
   `deploy/annotate_shot.py` (Pillow, no network): `python deploy/annotate_shot.py IN.png
   OUT.png --box x,y,w,h [--box ...] [--arrow x1,y1,x2,y2] [--label "text" at x,y]` draws
   red (#e11d48) 4 px boxes and arrows and a short white on red label (a label with any
   digit is refused: it is not copy checked, so numbers go in the caption). It reads and
   writes only `.png`/`.jpg` files inside the repo's `data/` folder (real path checked,
   never into `data/outreach_shots/`). You can use it by hand the same way. The client
   PDF shows each finding's screenshots under its text with the caption (at most 3 a
   finding, 12 in all; unlinked ones on a "More evidence" page). Captions follow the
   audit copy rules (at most 120 characters, no dashes, emoji, pricing or unrecorded
   numbers; the upload answers 422 `audit_rules` otherwise); the day 1 email never
   carries a screenshot.
6. User environment variables (Windows: `setx LEAD_AUDIT_API_URL "http://localhost:8000"`
   and `setx LEAD_AUDIT_API_KEY "<the OUTREACH_PREP_API_KEY value>"`, then open a new
   terminal). `LEAD_AUDIT_API_KEY` is the prep key, never the main `API_KEY`.
   Optional: `WEEKLY_PREP_MAX_LEADS` (default 30; the run also never plans more than the
   weekly cap remaining) and `WEEKLY_PREP_MAX_TURNS` (default 400, passed as
   `--max-turns`; the run writes its summary early when it runs low).
   `PREP_CLAUDE_MODEL` (default `sonnet`) picks the Claude model for the weekly run (set it in the
   same user environment; the app's own "Audit with Claude" button reads it from the app's `.env`).

Contact search and company size: each audit also records the person to email (name, role, a
public email with its source link, never constructed from a pattern; generic inboxes such as
`info@` do not count) and a company size band (over 50 Cr is LinkedIn only, no cold email), from
public pages only and never logged in. See the prompt step "find the real contact".

Isolation (three layers; know which one is the real guard):

- **The prep lock (server side, the guard that holds).** The run's browser can load any
  page, including the app itself: `app.py` serves the frontend at `/` and the main
  `API_KEY` is inlined into that bundle (`VITE_API_KEY`), so a page loaded from the app
  could call any route with the main key. So the launcher script (never the Claude run)
  calls `POST /api/outreach/prep-lock {"on": true}` with the prep key
  (`deploy/prep_launcher.py lock on`) before starting `claude`, and `{"on": false}`
  after it exits, also when it fails (PowerShell `finally`, sh `trap` on EXIT, INT,
  TERM, HUP). If the lock cannot be turned on, the run does not start. While the lock is
  on, every route that sends, starts sending or changes sending, cap or delivery state
  answers 423 `prep_running` for any key: resume (pausing still works), the weekly cap,
  day 1 batches, the follow-up run, retry, resolve delivery, reply tags (tagging
  Unsubscribe is always allowed, since it only stops sending), the confirmed
  off target archive, unarchiving a lead (an archived lead waiting for its follow-up
  would otherwise be picked up by the app's follow-up job), `/api/send` (including
  import sends), `/api/send-followup` and `/api/social/send`. Only the prep key can set
  it (the main key gets 403 `prep_key_only`). **One time token:** `lock on` gets a
  random token back (the app keeps only its sha256); clearing the lock before it
  expires needs the prep key AND that token (403 `prep_lock_token` otherwise), and
  turning it on again while it is on is refused (409 `prep_lock_active`). The launcher
  keeps the token in a script variable only: not in the environment `claude` inherits
  (the run does have the prep key there, for its client), not in the log, not on disk,
  and passes it as `prep_launcher.py lock off --token=...`. So a run that gets hold of
  the prep key still cannot unlock early. The lock expires on its own after
  `OUTREACH_PREP_LOCK_HOURS` (default 10); a stored expiry that is unreadable or later
  than now + that limit is rewritten to now + the limit, so it always ends. The banner
  shows "Weekly prep running, sending controls locked until HH:MM IST". The app's own
  timed follow-up job keeps running, so day 4 follow-ups due during the run are not
  lost.
- **Deny rules for secrets.** Both scripts pass `--disallowedTools` with `Grep`, `Glob`,
  `PowerShell`, the Read rules `Read(./.env)`, `Read(./.env.*)`, `Read(**/.env)`,
  `Read(**/.env.*)`, `Read(./data/*.db*)`, `Read(./data/*.sqlite*)` (the database is
  `data/database.sqlite`) and the read-only shell commands Claude Code would otherwise
  run unprompted (`cat`, `head`, `tail`, `grep`, `find`, `diff`, `sed`, `git`, `echo`).
  Deny rules win over every allow, including the default no-approval reads inside the
  working directory. The rule forms are the gitignore-style `Read(...)` patterns from
  the Claude Code permissions documentation (`./path` relative to the working
  directory, `**/name` at any depth); Claude Code applies Read denies to Grep and Glob
  only on a best-effort basis, which is why those two tools are denied outright.
- **Blocked origins (a soft layer).** The generated MCP config blocks the app's origins
  in the Playwright browser. Playwright MCP itself says `--blocked-origins` is not a
  security boundary and does not cover redirects, and a URL you did not list (another
  host name for the app) is not blocked. It lowers the chance; it does not guarantee.
- **The prep key's route table (limits the key only).** It stops the job's own key from
  sending; it does nothing about the main key in the bundle, which is why the prep lock
  exists.

For the strongest isolation, run the job under a **dedicated OS user** that cannot read
the repo's `.env` (or the database) at all and whose Claude Code login, settings and
files hold nothing else (no other MCP servers, no repo write access beyond
`data/weekly-prep/`); give that user only `LEAD_AUDIT_API_URL` and `LEAD_AUDIT_API_KEY`.
Keep `API_KEY` set on the server.

If the lock is stuck (the launcher was killed and its token is gone): wait for it to
expire (the banner shows when; at most `OUTREACH_PREP_LOCK_HOURS`); or, if you still have
the token from that run, `python deploy/prep_launcher.py lock off --token=<token>`; or, as
a last resort, clear it inside the container:

    docker compose exec web python -c "from storage import db; db.set_setting('outreach_prep_lock_until', ''); db.set_setting('outreach_prep_lock_token_sha256', '')"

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
  never sends, never changes the cap or the pause switch, and never logs in to Instagram;
  while it runs the prep lock makes the server refuse those changes from any key.

The run uses `claude -p` with `--model` set from `PREP_CLAUDE_MODEL` (default `sonnet`; the "Audit with Claude" button reads the same name from the app's `.env`, the scripts from their own environment) and a restricted `--allowedTools` list
(the browser MCP, Read of `docs/`, the prompt file and `data/weekly-prep/`, Write and Edit
under `data/weekly-prep/`, and Bash for the API client and the screenshot marker
`deploy/annotate_shot.py` only, no curl) and `--max-turns`.
It never skips permissions. Re-running is safe: leads that already have a manual audit
are skipped.

# Audit with Claude (live, one lead, from the app)

The Outreach lead panel has an "Audit with Claude" button (step 2, The audit). It starts
ONE headless Claude Code run on the computer that runs the app, in the weekly job's
single lead mode: a browser window opens there and you can watch it visit the lead's
website and public Instagram while the panel shows a live "Now doing" feed (every 2
seconds), a Stop button and the result. It saves the audit and screenshots and stops; it
never queues and never sends.

Setup on that computer (the app must run there directly, not inside Docker, because the
run needs the `claude` command and a desktop for the window):

1. Claude Code installed and logged in (`claude login`, your own plan; no API key).
2. `python` and `npx` (Node.js) on PATH.
3. In the app's `.env`: `OUTREACH_LIVE_AUDIT=true`, `OUTREACH_PREP_API_KEY` set (different
   from `API_KEY`), and `LIVE_AUDIT_APP_URL` if the app is not on `http://127.0.0.1:8000`.
   Optional: `LIVE_AUDIT_MAX_MINUTES` (default 30).
4. `LIVE_AUDIT_BROWSER`:
   - `playwright` (default): the weekly job's Playwright browser in a visible window,
     signed out of everything, with the app's own addresses blocked.
   - `chrome`: your own Chrome through the Claude in Chrome extension (`claude --chrome`),
     so you see the cursor in your browser. Best effort: it needs the extension installed,
     connected and signed in to the same claude.ai account as Claude Code, and Claude Code
     logged in with `/login` (not an API key or `setup-token`). It can see the sites you are
     signed in to (the prompt tells it to use public pages only, and the tools that type
     into forms, run scripts or upload are denied), and the blocked addresses layer does not
     apply. If no browser is connected the run stops at once with "Chrome is not connected".
     On 2026-11-23 the tools were confirmed to load in `claude -p --chrome`, but a full
     Chrome run was not tested.

Guards: every guard of the weekly job applies (prep key with its 7 routes through
`deploy/outreach_prep_client.py`, `--strict-mcp-config`, the deny list, Write only under
`data/weekly-prep/work/`). The app itself turns the prep lock on before the run and off
when it ends, fails, hits the time limit or you press Stop, so nothing can be sent while
it works; only one audit (or the weekly job) runs at a time. The run gets a minimal
environment without the app's secrets. Its feed is `data/weekly-prep/live/<lead id>.jsonl`
(written only through the client's `progress` command) and its output log
`data/weekly-prep/live/<lead id>.log`. If the app restarts during a run, the lock ends on
its own after `OUTREACH_PREP_LOCK_HOURS`.
