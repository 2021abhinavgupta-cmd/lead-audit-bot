# Outreach Rework Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop all sending from mmga.agency now, then rebuild cold outreach as a hand audited, Instagram led, 30 per week, 2 touch sequence sent from a separate outreach domain, with a Replies inbox and weekly analytics.

**Architecture:** A send guard (`emailer/send_guard.py`) is called at the one chokepoint every email passes (`BaseSender`) and again at every route and scheduler job; it enforces the global pause, the outreach sender identity and the weekly/daily caps. A new `outreach/` package (store, lead rules, audits, copy, runner, sequence, analytics) plus `outreach_leads` / `outreach_batches` / `outreach_audits` tables is the only place a cold first touch can start; Social, Full Audit and Import feed it. A new `OutreachView.jsx` tab and a global `SendingBanner.jsx` carry the UI.

**Tech Stack:** Python 3.11, FastAPI, SQLite (`PRAGMA user_version` migrations), stdlib `smtplib`/`imaplib`, boto3 (SES), Playwright `render_pdf` (existing), pytest + pytest-asyncio, React 19 + Vite + axios (no JS test runner: frontend is tested by reading the source from pytest, as `test_import_view_reaudit_confirm.py` does).

**Spec:** `docs/superpowers/specs/2026-11-17-outreach-rework-design.md` (decisions D1 to D5 in `.superpowers/sdd/outreach-rework/brief-and-decisions.md`).

---

## Global Constraints

- Branch `feat/outreach-rework`. One commit per task. Never commit to `main`. Commit bodies plain ASCII.
- **Schema versions:** current max is **v17** (`storage/db.py:330-338`). This plan adds **v18** (`app_settings`, Task 1), **v19** (`outreach_leads`, `outreach_batches`, `import_leads.archived_reason/archived_at`, Task 4), **v20** (`outreach_audits`, Task 5), **v21** (`email_history.delivery_status`, Task 8: taken during Task 8 for the delivery unknown flag), **v22** (`outreach_batches.heartbeat_at`, `outreach_leads.reached_transport`, Task 8 review fixes), **v23** (backfill `outreach_leads.reached_transport` on old failures, Task 8 re-review), **v24** (`outreach_leads.subject_2/body_2`, the day 4 copy stored at queue time, Task 9), **v25** (`email_replies` reply inbox columns, Task 10), **v26** (`email_history.open_tracked`, Task 10 review fixes). Re-read the max version before each migration; if another branch already took a number, take the next free one and update this plan. Every `ALTER TABLE ADD COLUMN` skips a column that already exists (the v17 pattern).
- **Defaults:** sending paused when the `app_settings` row `sending_paused` is missing; `MAIN_SENDING_DOMAINS="mmga.agency"`; `OUTREACH_REQUIRED=true`; `OUTREACH_PROVIDER="smtp"`; `OUTREACH_SMTP_HOST="smtp.gmail.com"`, `OUTREACH_SMTP_PORT=587`, `OUTREACH_IMAP_HOST="imap.gmail.com"`; `WEEKLY_SEND_CAP=30`; `WEEKLY_SEND_WARN=25`; week starts Monday 00:00 `Asia/Kolkata`; `DAILY_EMAIL_LIMIT` unchanged (50); `LEGACY_COLD_SENDS=false`; `OUTREACH_PROOF_LINE=""`; `REPLY_POLL_MINUTES=15`; `OUTREACH_SEND_GAP_MIN_S=60`, `OUTREACH_SEND_GAP_MAX_S=240`; follow-up due 10:00 IST on day 4 (day 1 = send date + 3 days), weekdays only, abandoned after day 5 (`OUTREACH_FOLLOWUP_LAST_DAY=5`, owner decision 2026-11-18; was day 9); `MIN_SEND_SCORE=4`; followers sweet spot 5,000 to 500,000; "posts regularly" = `posts_last_30_days >= 4`; day 1 body at most 100 words; `brand_observation` at most 35 words; follow-up points 3 to 5; manual findings 1 to 8; screenshot upload at most 5 MB decoded, PNG or JPEG.
- **HTTP codes:** paused `423 {"code":"sending_paused"}`; sender problems `409 {"code":"main_domain_sender"|"outreach_sender_missing"|"outreach_not_ready"}`; caps `429 {"code":"weekly_cap"|"daily_cap"}`; legacy cold `409 {"code":"legacy_cold_disabled"}`; mixed geography `409 {"code":"mixed_geography"}`; missing variables `409 {"code":"missing_variables","missing":[...]}`. Every `detail` is a dict with `message` and `code`, except the existing daily cap message strings in `/api/send` and `/api/send-followup`, which stay word for word (`ImportView.jsx:333` matches them).
- **Guard access:** always `from emailer import send_guard` then `send_guard.check(...)`. Never `from emailer.send_guard import check` (the conftest fixture patches the module attribute).
- **Copy rules (all outreach copy and manual audits):** no `-`, U+2010 to U+2015, U+2212; no `importer/presend_gate.BANNED_PHRASES`; no `\d+\s*[x×]\b`, "guarantee", "ROI", "industry average", "on average", "benchmark"; no pricing words (`price`, `pricing`, `cost you`, `rs.`, `inr`, `aed`, `₹`); no emoji; no "full service agency"; no MMGA intro; no proof line unless `OUTREACH_PROOF_LINE` is set; no number in hand written text that is not a recorded number (or in the brand name or handle).
- **Variants (email_history.variant):** `outreach-d1-india`, `outreach-d1-intl`, `outreach-d4`, `social-email` (Task 3).
- Match the codebase style: `print("[Tag] ...")` logging, broad `except Exception` with safe fallbacks where the surrounding code does so, sync DB calls wrapped in `asyncio.to_thread` inside routes, routes `Depends(require_api_key)` + `rate_limit(...)`, and every new route registered above the `/` static mount in `app.py`.
- Tests never touch the network, a real mailbox or a real SMTP server; tests that touch the DB monkeypatch `db.DB_PATH` to `tmp_path`.
- Run the full suite (`pytest -q`) at the end of every task; it must stay green.

## Review Focus

1. Can ANY path (route, scheduler job, `warmup_send.py`, `send_approved.py`, a background runner) put a message on the wire while paused or with an mmga.agency From? Look for sends that bypass `BaseSender`.
2. Are the caps counted from `email_history` for every path, and is every send path logging a row with the real sender address?
3. Does any reply (genuine, matched by thread or address) stop the day 4 touch, including a reply that arrives between the reply check and the send?
4. Do hand written audits and rendered copy obey the copy rules, and can a number reach an email that the auditor did not record?
5. Do migrations v18 to v26 run cleanly on a copy of the real database (including a rerun) and does `log_reply` preserve tags and seen flags on a rescan?

---

### Task 1: Global sending pause (default ON)

**Files:**
- Create: `emailer/send_guard.py`, `frontend/src/SendingBanner.jsx`, `test_send_pause.py`
- Modify: `storage/db.py` (v18 + `get_setting`/`set_setting`), `config.py`, `emailer/base_sender.py`, `app.py`, `main.py`, `conftest.py`, `pytest.ini`, `frontend/src/App.jsx` (two lines: import + render)
- (This task is deliberately wider than the others: it is the one cross cutting stop.)

**Interfaces:**
- Consumes: `db.init_db` migration chain; `BaseSender.send_email` (`emailer/base_sender.py:790`), `send_designed_email` (`:866`), `send_followup` (`:884`); routes `/api/send` (`app.py:1424`), `/api/send-followup` (`app.py:1917`), `/api/social/send` (`app.py:2121`); `main.run_batch` (`main.py:206`), `main.run_followups` (`main.py:257`).
- Produces:
  - `db.get_setting(key: str, default: str | None = None) -> str | None`, `db.set_setting(key: str, value: str) -> None` (table `app_settings(key TEXT PRIMARY KEY, value TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)`, v18).
  - `config.MAIN_SENDING_DOMAINS: list[str]`, `config.OUTREACH_FROM_EMAIL: str`, `config.OUTREACH_REQUIRED: bool`.
  - `send_guard.SendRefused(Exception)` with `.code: str`, `.message: str`, `.http_status: int`, `.to_detail() -> dict`.
  - `send_guard.is_paused() -> bool`, `send_guard.set_paused(paused: bool) -> None` (raises `SendRefused(409, "outreach_not_ready")` with `.problems` when unpausing with blockers), `send_guard.domain_of(email: str) -> str`, `send_guard.is_main_domain(domain: str) -> bool`, `send_guard.unpause_blockers() -> list[str]`, `send_guard.check(from_email: str, to_email: str, *, kind: str = "first_touch") -> None`, `send_guard.status() -> dict` (`{"paused", "unpause_blockers", "outreach": {"from_email", "domain"}}`).
  - Routes `GET /api/sending/status` (120/60s), `POST /api/sending/pause` body `{"paused": bool}` (10/60s).
  - `app._guard_send(from_email: str, to_email: str, kind: str) -> None` (async; maps `SendRefused` to `HTTPException(e.http_status, e.to_detail())`).

- [ ] **Step 1: Write the failing tests** in `test_send_pause.py` (all marked `@pytest.mark.real_send_guard`, DB in `tmp_path`):
  - `test_missing_setting_means_paused`: fresh DB -> `send_guard.is_paused() is True`.
  - `test_check_refuses_while_paused`: `pytest.raises(SendRefused)` with `code == "sending_paused"` and `http_status == 423`.
  - `test_main_domain_sender_refused_even_when_unpaused`: `db.set_setting("sending_paused", "0")`; `check("k@mmga.agency", "x@y.com")` raises `code == "main_domain_sender"`; also `"k@mail.mmga.agency"`.
  - `test_unpause_refused_without_outreach_sender`: `config.OUTREACH_FROM_EMAIL = ""` -> `set_paused(False)` raises `code == "outreach_not_ready"` and the setting stays paused.
  - `test_unpause_refused_for_main_domain_outreach_address`: `OUTREACH_FROM_EMAIL = "k@mmga.agency"` -> refused, a problem mentions "main domain".
  - `test_pause_always_allowed`.
  - `test_base_sender_send_email_refused_while_paused`: a `BaseSender` subclass whose `_transport_send` records calls; `send_email` raises `SendRefused`; zero transport calls. Same for `send_designed_email`.
  - `test_send_followup_returns_false_while_paused`: returns `False`, zero transport calls.
  - `test_api_send_423_while_paused`, `test_api_send_followup_423_while_paused`, `test_api_social_send_423_while_paused` (TestClient, the route's transport is a recording fake; assert 423 and `detail["code"] == "sending_paused"` and no transport call; for `/api/send` assert the import lead is NOT claimed).
  - `test_status_route_reports_paused_and_blockers`, `test_pause_route_unpause_409_with_problems`.
  - `test_run_batch_and_run_followups_do_nothing_while_paused` (monkeypatch `main.sheets`/`main.ses` with recording fakes; assert no Sheets read and no send).
  - `test_warmup_send_refused_while_paused` (`warmup_send.run_warmup` with a fake recipients loader and a recording transport: zero transport calls).
  - `test_guard_is_called_through_the_module_attribute`: source check that `app.py`, `emailer/base_sender.py` and `main.py` never contain `from emailer.send_guard import`.
  - `test_frontend_banner_rendered_on_every_view`: `App.jsx` imports `SendingBanner` and renders `<SendingBanner` outside every `currentView === ...` block; `SendingBanner.jsx` calls `/api/sending/status` and `/api/sending/pause` and disables the resume button when `unpause_blockers.length`.

- [ ] **Step 2: Run** `pytest test_send_pause.py -v` — expect failures (`ModuleNotFoundError: emailer.send_guard`).

- [ ] **Step 3: Implement.**
  - `storage/db.py`: v18 block creating `app_settings`; `get_setting`/`set_setting`.
  - `config.py`: `MAIN_SENDING_DOMAINS = [d.strip().lower() for d in os.getenv("MAIN_SENDING_DOMAINS", "mmga.agency").split(",") if d.strip()]`, `OUTREACH_FROM_EMAIL = (os.getenv("OUTREACH_FROM_EMAIL") or "").strip()`, `OUTREACH_REQUIRED = os.getenv("OUTREACH_REQUIRED", "true").strip().lower() not in ("false", "0", "no")`.
  - `emailer/send_guard.py`: `is_paused()` returns `db.get_setting("sending_paused") != "0"` (any read error -> paused). `check()`: paused -> 423; then when `OUTREACH_REQUIRED`: From domain is main (equal or subdomain) -> 409 `main_domain_sender`; no outreach address configured, or From domain != outreach domain -> 409 `outreach_sender_missing`. `unpause_blockers()`: no outreach address; outreach address on a main domain. `set_paused(True)` always writes `"1"`.
  - `emailer/base_sender.py`: first line of `send_email` and `send_designed_email`: `send_guard.check(self.from_email, to_email, kind=send_kind)` (new keyword `send_kind: str = "first_touch"`); `send_followup`: `try: send_guard.check(..., kind="followup") except send_guard.SendRefused as e: print(f"[{self.provider_name}] Follow-up refused: {e.message}"); return False`.
  - `app.py`: `_guard_send`; call it at the top of `/api/send` (before the daily cap check, so nothing is claimed), `/api/send-followup` (before the daily cap check), `/api/social/send` (before the `try`); the two `/api/sending/*` routes (unpause maps `SendRefused` to 409 with `problems`).
  - `main.py`: `run_batch` and `run_followups` start with `if send_guard.is_paused(): print("[Batch] Sending is paused; nothing to do."); return`.
  - `conftest.py`: autouse fixture `_permissive_send_guard(request, monkeypatch)`: unless `request.node.get_closest_marker("real_send_guard")`, patch `send_guard.check` and (Task 3) `send_guard.check_legacy_route` with no-ops (use `raising=False` for the not-yet-existing one). `pytest.ini`: register `real_send_guard`.
  - `SendingBanner.jsx`: fetches status on mount and every 30 s; red bar when paused with the blockers list and a disabled "Resume sending"; slim bar with From address when running; "Pause now" always; `window.confirm` before resuming. `App.jsx`: import and render above `<main>`.

- [ ] **Step 4: Run** `pytest test_send_pause.py -v` (all pass), then `pytest -q` (suite green). `cd frontend && npm run lint && npm run build`.

- [ ] **Step 5: Commit**
  ```bash
  git add emailer/send_guard.py emailer/base_sender.py storage/db.py config.py app.py main.py conftest.py pytest.ini frontend/src/SendingBanner.jsx frontend/src/App.jsx test_send_pause.py
  git commit -m "feat(send): global sending pause, default on, enforced in BaseSender, routes and scheduler"
  ```

---

### Task 2: Outreach sender (SMTP or SES) and outreach IMAP

**Files:**
- Create: `emailer/smtp_sender.py`, `emailer/outreach_config.py`, `test_outreach_sender.py`
- Modify: `config.py`, `emailer/__init__.py`, `emailer/base_sender.py` (constructor: `from_name`, `reply_to`), `emailer/ses_sender.py` (constructor), `emailer/send_guard.py` (`unpause_blockers` adds readiness), `emailer/reply_checker.py` (mailbox list), `app.py` (test-connection route, `log_email` sender address)

**Interfaces:**
- Consumes: `send_guard.unpause_blockers`, `BaseSender._transport_send` contract (`TransientSendError` vs permanent), `GmailSender` SMTP error mapping (`emailer/gmail_sender.py:62-100`) as the model.
- Produces:
  - `config.OUTREACH_PROVIDER, OUTREACH_FROM_NAME, OUTREACH_REPLY_TO, OUTREACH_SMTP_HOST, OUTREACH_SMTP_PORT, OUTREACH_SMTP_USER, OUTREACH_SMTP_PASSWORD, OUTREACH_IMAP_HOST, OUTREACH_IMAP_USER, OUTREACH_IMAP_PASSWORD`.
  - `BaseSender.__init__(self, from_email: str | None = None, *, from_name: str = "", reply_to: str = "")`; `BaseSender.reply_to` returns the per-instance override first.
  - `SMTPSender(BaseSender).__init__(self, *, host: str, port: int, user: str, password: str, from_email: str, from_name: str = "", reply_to: str = "")`, `provider_name = "SMTP"`, `check_quota()` = `{Max24HourSend: DAILY_EMAIL_LIMIT, SentLast24Hours: db.count_emails_sent_today(), Remaining}`.
  - `SESSender.__init__(self, from_email: str | None = None, *, from_name: str = "", reply_to: str = "")`.
  - `outreach_config.identity() -> dict`, `readiness() -> dict` (`{"ready": bool, "problems": list[str], "from_email", "domain", "provider", "imap_configured": bool}`), `build_sender() -> BaseSender`, `test_connection(smtp_factory=smtplib.SMTP, imap_factory=imaplib.IMAP4_SSL) -> dict` (`{"smtp": "ok"|"error: ...", "imap": "ok"|"error: ..."}`, never sends).
  - `reply_checker._mailboxes() -> list[dict]` (`{"label": "outreach"|"legacy", "host", "user", "password"}`); `check_replies()` summary gains `"mailboxes": {label: "ok"|"error: ..."}`.
  - Route `POST /api/sending/test-connection` (5/60s).

- [ ] **Step 1: Write the failing tests** (`test_outreach_sender.py`):
  - `test_get_sender_returns_outreach_smtp_sender_when_configured`: set `OUTREACH_FROM_EMAIL="kshitij@mmgaoutreach.com"`, password set -> `isinstance(get_sender(), SMTPSender)`, `from_email` equals it.
  - `test_from_header_has_display_name_and_reply_to_is_outreach`: build an initial message; `msg["From"] == "Kshitij Gupta <kshitij@mmgaoutreach.com>"`, `msg["Reply-To"] == "kshitij@mmgaoutreach.com"`, `List-Unsubscribe` mailto is the outreach address, Message-ID domain is `mmgaoutreach.com`.
  - `test_smtp_sender_starttls_login_and_retry_on_4xx` (recording fake `smtplib.SMTP`, same shape as `test_gmail_sender.py`).
  - `test_ses_sender_can_send_as_outreach_address` (fake boto client: `Source == outreach address`).
  - `test_readiness_lists_every_missing_piece`: no password -> "SMTP password"; no IMAP -> "IMAP"; main domain -> "main domain".
  - `test_unpause_allowed_once_ready` (`real_send_guard`): all set -> `set_paused(False)` succeeds and `check(outreach_from, "x@y.com")` passes.
  - `test_guard_refuses_legacy_sender_when_outreach_required` (`real_send_guard`): unpaused, `check("k@mmga.agency", ...)` -> `main_domain_sender`; `check("other@elsewhere.com", ...)` -> `outreach_sender_missing`.
  - `test_test_connection_never_sends`: fake SMTP records no `send_message`/`sendmail`; IMAP fake records login + select only.
  - `test_reply_checker_scans_both_mailboxes_and_survives_one_failure` (fake IMAP factory keyed by host; legacy raises; outreach returns one reply; summary `mailboxes == {"outreach": "ok", "legacy": "error: ..."}` and the reply is logged).
  - `test_own_outreach_addresses_are_never_replies`.
  - `test_log_email_uses_real_sender_address`: source check that `app.py` and `main.py` no longer pass `config.FROM_EMAIL` to `db.log_email`.

- [ ] **Step 2: Run** `pytest test_outreach_sender.py -v` — expect failures.

- [ ] **Step 3: Implement** as specified; `get_sender()` returns `outreach_config.build_sender()` when `config.OUTREACH_FROM_EMAIL` is set, else the existing branch. `build_sender()` returns `SESSender(from_email=..., from_name=..., reply_to=...)` for `ses`, `SMTPSender(...)` otherwise. `readiness()` problems: no From address; From on a main domain; `smtp` without host/user/password, or `ses` without AWS keys; no IMAP host/user/password. `send_guard.unpause_blockers()` returns identity problems plus `readiness()["problems"]` (deduplicated). In `/api/send`, `/api/send-followup` and `main.run_followups` pass `ses.from_email` to `db.log_email`. Banner: a "Test connection" button showing the result.

- [ ] **Step 4: Run** `pytest test_outreach_sender.py test_gmail_sender.py test_reply_detection.py test_send_pause.py -v`, then `pytest -q`.

- [ ] **Step 5: Commit** `git commit -m "feat(send): outreach sender identity (SMTP or SES), outreach IMAP, readiness gate for resuming"`

---

### Task 3: Weekly cap (30, warn 25, Monday IST) and legacy cold guard

**Files:**
- Create: `test_weekly_cap.py`
- Modify: `emailer/send_guard.py`, `storage/db.py` (`count_emails_sent_since`, `has_genuine_reply_from`), `config.py`, `app.py` (status payload, legacy guard calls, social send logging), `frontend/src/SendingBanner.jsx`

**Interfaces:**
- Consumes: `email_history` (`storage/db.py:29`), `email_replies` (`:112`), `db.count_emails_sent_today` (`:383`).
- Produces:
  - `config.WEEKLY_SEND_CAP = 30`, `config.WEEKLY_SEND_WARN = 25`, `config.LEGACY_COLD_SENDS = False`.
  - `db.count_emails_sent_since(utc_iso: str) -> int` (`timestamp >= ?`), `db.has_genuine_reply_from(email: str) -> bool` (a row with `target_email` or `from_email` equal, `is_auto = 0`, `is_bounce = 0`).
  - `send_guard.week_start_utc(now: datetime | None = None) -> datetime` (naive UTC), `send_guard.weekly_usage(now=None) -> dict` (`sent, cap, warn_at, remaining, warning, blocked, week_start_ist, resets_at_ist`), `send_guard.daily_usage() -> dict`.
  - `send_guard.check` additionally raises `429 weekly_cap` / `429 daily_cap`.
  - `send_guard.check_legacy_route(to_email: str, *, sector: str = "") -> None` (raises `409 legacy_cold_disabled`).
  - `/api/sending/status` adds `weekly`, `daily`.

- [ ] **Step 1: Write the failing tests** (`@pytest.mark.real_send_guard`, unpaused and outreach configured via monkeypatch):
  - `test_week_starts_monday_midnight_ist`: `now = datetime(2026, 11, 18, 3, 0)` (UTC, a Wednesday) -> `week_start_utc == datetime(2026, 11, 15, 18, 30)`; `now = datetime(2026, 11, 15, 18, 29)` -> previous week `datetime(2026, 11, 8, 18, 30)`.
  - `test_weekly_usage_warns_at_25_blocks_at_30` (insert history rows with explicit timestamps): 24 -> no warning; 25 -> `warning True`; 30 -> `blocked True`, `remaining 0`.
  - `test_rows_before_monday_ist_do_not_count` (a row at Sunday 18:29 UTC is last week).
  - `test_check_raises_weekly_cap_at_30` (`code == "weekly_cap"`, `http_status == 429`) and `test_check_raises_daily_cap`.
  - `test_followups_count_toward_weekly_cap`.
  - `test_social_send_logs_history_row` (TestClient with a fake sender returning a message id: one `email_history` row, variant `social-email`, sender = the sender's `from_email`).
  - `test_legacy_route_refuses_cold_recipient` and `test_legacy_route_allows_recipient_who_replied`.
  - `test_agriculture_and_textile_never_cold_even_with_legacy_enabled`.
  - `test_api_send_returns_409_legacy_cold_disabled_for_dashboard_and_import` (import lead stays `approved`, not claimed).
  - `test_banner_shows_weekly_counter_and_amber_at_warn` (source check of `SendingBanner.jsx` for `weekly.sent`, `weekly.cap`, `weekly.warning`).

- [ ] **Step 2: Run** `pytest test_weekly_cap.py -v` — expect failures.

- [ ] **Step 3: Implement.** IST boundary with `zoneinfo.ZoneInfo("Asia/Kolkata")`; format the UTC bound as `"%Y-%m-%d %H:%M:%S"` to compare with `CURRENT_TIMESTAMP` strings. `check()` order: pause, sender, weekly, daily. In `app.py` call `send_guard.check_legacy_route(send_to, sector=(draft or {}).get("sector", ""))` in `/api/send` after `_guard_send` and before any claim (the import branch passes `sector=""`); in `/api/send-followup` with the original row's sector; in `/api/social/send`. `/api/social/send` logs `db.log_email(req.company, "", req.target, sender.from_email, req.subject, req.body, message_id=message_id, variant="social-email")`.

- [ ] **Step 4: Run** `pytest test_weekly_cap.py test_send_pause.py test_import_send.py test_accuracy_guards.py -v`, then `pytest -q`; frontend lint + build.

- [ ] **Step 5: Commit** `git commit -m "feat(send): weekly cap 30 (warn 25, Monday IST) on every path, legacy routes cannot cold email"`

---

### Task 4: Outreach lead store, scoring 1 to 5, archive (schema v19)

**Files:**
- Create: `outreach/__init__.py`, `outreach/store.py`, `outreach/leads.py`, `test_outreach_leads.py`
- Modify: `storage/db.py` (v19), `storage/import_store.py` (archive columns respected by `list_leads`, `archive_lead`/`unarchive_lead`)

**Interfaces:**
- Consumes: `importer/csv_rules._norm_country` output (country names), `analyzer/social_audit.lead_score` result (stored only).
- Produces:
  - Tables (v19): `outreach_leads` (columns listed in spec section 5), `outreach_batches(id, created_at, geography, lead_ids_json, status, sent_count, failed_count, error)`, `import_leads.archived_reason TEXT`, `import_leads.archived_at DATETIME`. Indexes on `outreach_leads(status)`, `outreach_leads(email)`, `outreach_leads(instagram_handle)`.
  - `outreach.leads`: `INDUSTRIES: dict[str, str]`, `GEOGRAPHIES: dict[str, str]` (`india`, `uae`, `uk_sg`, `other`), `REVENUE_BANDS`, `ARCHIVE_REASONS`, `STATUSES = ("needs_research", "ready", "queued", "sending_1", "sent_1", "sending_2", "inactive", "replied_manual", "bounced", "unsubscribed", "failed")`, `geography_from_country(country: str) -> str`, `normalise_handle(raw: str) -> str` (reuse the rules of `frontend/src/fullAudit.js:parseInstagramUsername`), `effective_numbers(lead: dict, audit: dict | None) -> dict`, `score(lead: dict, numbers: dict) -> dict` (`{"score": int, "criteria": {"has_instagram", "followers_in_range", "posts_regularly", "sells_d2c", "brand_visible"}, "reasons": [...]}`), `base_status(lead: dict) -> str` (`needs_research` without handle else `ready`), `off_target_reason(industry_text: str, organization: str) -> str | None`.
  - `outreach.store`: `create_lead(fields: dict) -> int`, `get_lead(lead_id: int) -> dict | None`, `list_leads(*, status: str | None = None, geography: str | None = None, include_archived: bool = False) -> list[dict]`, `update_lead(lead_id: int, *, only_if_status: tuple | None = None, **fields) -> bool` (compare and set, sets `updated_at`), `archive(lead_id: int, reason: str) -> None`, `unarchive(lead_id: int) -> None`, `find_active_by_email(email: str) -> list[dict]`, `find_by_handle(handle: str) -> dict | None`.

- [ ] **Step 1: Write the failing tests:**
  - `test_v19_migration_adds_tables_and_import_archive_columns_and_is_rerunnable` (run `init_db` twice; `PRAGMA user_version >= 19`).
  - `test_lead_without_handle_is_needs_research`; `test_lead_with_handle_is_ready`.
  - `test_score_counts_the_five_criteria`: all five met -> 5; no handle -> 0; followers 4,999 -> criterion false, 5,000 and 500,000 true, 500,001 false.
  - `test_unknown_posting_activity_never_counts` (`posts_last_30_days` None -> false).
  - `test_manual_numbers_win_over_auto_snapshot` (`effective_numbers`).
  - `test_geography_from_country`: India, United Arab Emirates, UAE, United Kingdom, Singapore, Germany -> `india, uae, uae, uk_sg, uk_sg, other`.
  - `test_off_target_reason` for "Agriculture", "Textiles exporter", "Information Technology & Services", "Industrial machinery manufacturer" and `None` for "Cosmetics", "Restaurants".
  - `test_archive_hides_from_default_list_and_keeps_data` (row still exists; `include_archived=True` returns it; unarchive restores).
  - `test_import_list_leads_excludes_archived_by_default`.
  - `test_update_lead_compare_and_set` (wrong `only_if_status` returns False, row unchanged).

- [ ] **Step 2: Run** `pytest test_outreach_leads.py -v` — expect failures.

- [ ] **Step 3: Implement** (store functions follow `storage/import_store.py` conventions: own `sqlite3.connect`, `Row` factory, JSON columns decoded in `_decode`).

- [ ] **Step 4: Run** `pytest test_outreach_leads.py test_import_store.py -v`, then `pytest -q`.

- [ ] **Step 5: Commit** `git commit -m "feat(outreach): lead store with industry, geography, score 1 to 5 and archive (schema v19)"`

---

### Task 5: Assisted audit intake (D5): manual audits, screenshots, PDF accepts manual why/fix

**Files:**
- Create: `outreach/audits.py`, `outreach/rules.py` (shared copy rules), `test_outreach_audits.py`
- Modify: `storage/db.py` (v20), `app.py` (audit routes, `SocialPdfIssue.why/fix`), `reporting/social_pdf.py` (`build_long_html` uses per-issue `why`/`fix`)

**Interfaces:**
- Consumes: `outreach.store.get_lead/update_lead`, `importer.presend_gate.BANNED_PHRASES`, `reporting.social_pdf.why_for/fix_for` (`reporting/social_pdf.py:172-176`).
- Produces:
  - Table (v20) `outreach_audits(id, lead_id, source, auditor, audited_on, brand_observation, findings_json, numbers_json, screenshots_json, stat_choice, created_at, updated_at, UNIQUE(lead_id, source))`.
  - `outreach.rules`: `DASHES` (regex), `has_dash(text) -> bool`, `banned_hits(text) -> list[str]`, `claim_hits(text) -> list[str]`, `numbers_in(text) -> set[str]` (commas removed, `12K` -> `12000`), `allowed_numbers(numbers: dict, *, brand: str, handle: str) -> set[str]`, `text_problems(text: str, *, field: str, allowed: set[str], check_numbers: bool = True) -> list[str]`.
  - `outreach.audits`: `validate_manual_audit(payload: dict, *, lead: dict) -> tuple[dict, list[str]]`, `save_manual_audit(lead_id: int, clean: dict, *, auditor: str) -> dict`, `save_auto_audit(lead_id: int, snapshot: dict) -> None`, `get_audits(lead_id: int) -> dict` (`{"manual", "auto", "effective"}`), `effective_audit(lead_id: int) -> dict | None`, `save_screenshot(lead_id: int, filename: str, content: bytes, *, caption: str, finding: int | None) -> dict`, `screenshot_path(lead_id: int, name: str) -> str | None`.
  - Pydantic `ManualAuditIn {auditor: str<=80, audited_on: date, brand_observation: str<=400, stat_choice: str<=40 = "", numbers: {followers, following, posts_count, posts_last_30_days: int|None ge 0; median_likes, median_comments: float|None ge 0; last_post_date: date|None; other: list[{label<=80, value<=40}] max 10}, findings: list[{severity: Literal["high","medium","low"], label<=120, detail<=600, why<=600, fix<=600}] 1..8}`.
  - Routes: `PUT /api/outreach/leads/{id}/audit` (30/60s; 422 `{"problems": [...]}`, nothing saved), `GET /api/outreach/leads/{id}/audit` (120/60s), `POST /api/outreach/leads/{id}/audit/screenshots` (`{filename, caption, finding, content_base64}`, 20/60s), `GET /api/outreach/leads/{id}/audit/screenshots/{name}` (120/60s).
  - `SocialPdfIssue.why: str = Field("", max_length=1000)`, `.fix: str = Field("", max_length=1000)`; `build_long_html` column texts `i.get("why") or why_for(label)` and `i.get("fix") or fix_for(label)` (also in `theme.closing_page`'s top three).
  - Saving a manual audit on a `queued` lead sets it back to `ready` and clears `subject_1`, `body_1`, `pdf_path`, `pdf_sha256` (compare and set).

- [ ] **Step 1: Write the failing tests:**
  - `test_valid_manual_audit_saves_and_is_effective`.
  - `test_dash_anywhere_is_refused` (observation, label, detail, why, fix; each dash code point).
  - `test_number_not_recorded_is_refused` ("posts 3 times a week" with no 3 recorded -> problem names `3`); `test_recorded_numbers_pass_in_comma_and_k_forms` (followers 12400 recorded, text "12,400" and "12.4K" pass).
  - `test_brand_and_handle_digits_are_allowed` (brand "Studio 54").
  - `test_benchmark_and_banned_phrases_refused` ("3x more", "industry average", "guaranteed results").
  - `test_observation_over_35_words_refused`; `test_more_than_8_findings_refused`.
  - `test_put_audit_requires_api_key_and_returns_422_with_problems_without_saving` (TestClient with `API_KEY` set).
  - `test_editing_audit_unqueues_lead`.
  - `test_screenshot_upload_png_and_jpeg_only_and_size_capped` (magic bytes; 5 MB + 1 refused; a `.png` name with JPEG bytes stored by real type; path stays inside `data/screenshots/outreach/<id>/`; `../` in filename ignored).
  - `test_screenshot_get_rejects_unknown_name`.
  - `test_long_pdf_uses_manual_why_and_fix_escaped`: `build_long_html` with an issue `{"label": "Reels stopped in March", "why": "<b>x</b> why text", "fix": "fix text"}` contains `&lt;b&gt;x&lt;/b&gt; why text` and `fix text`, not `GENERIC_WHY`; and `test_social_pdf.assert_no_internal_material` still passes.
  - `test_long_pdf_without_manual_text_is_byte_identical_to_before` (render a fixed fixture before/after; compare to a stored expected string generated at the start of the task).

- [ ] **Step 2: Run** `pytest test_outreach_audits.py -v` — expect failures.

- [ ] **Step 3: Implement.** Screenshot names `<sha256[:16]>.<png|jpg>`; directory `os.path.join(SCREENSHOTS_DIR, "outreach", str(lead_id))` with a realpath containment check. `audited_on` is stored as given; `stat_choice` validated against `outreach.copy.stat_options` keys once Task 6 lands (in this task accept any of `last_post`, `posts_30d`, `typical_likes`, `followers` or empty).

- [ ] **Step 4: Run** `pytest test_outreach_audits.py test_social_pdf.py test_combined_pdf.py -v`, then `pytest -q`.

- [ ] **Step 5: Commit** `git commit -m "feat(outreach): assisted audit intake, manual findings and numbers via authenticated API, PDF takes manual why/fix (schema v20)"`

---

### Task 6: Template engine and the new day 1 / day 4 copy

**Files:**
- Create: `outreach/copy.py`, `test_outreach_copy.py`
- Modify: `config.py` (`OUTREACH_PROOF_LINE`, `OUTREACH_SIGN_OFF = "Kshitij"`)

**Interfaces:**
- Consumes: `outreach.rules`, `outreach.audits.effective_audit` shape, `outreach.leads.INDUSTRIES/GEOGRAPHIES`.
- Produces:
  - `REQUIRED_VARS = ("brand_name", "instagram_handle", "brand_observation", "instagram_stat")`.
  - `stat_options(audit: dict, today: date) -> list[tuple[str, str]]` (keys `last_post`, `posts_30d`, `typical_likes`, `followers`; rules in spec section 7).
  - `instagram_stat(audit: dict, today: date) -> str`.
  - `missing_vars(lead: dict, audit: dict | None, today: date) -> list[str]`.
  - `variant_for(geography: str) -> str` (`outreach-d1-india` | `outreach-d1-intl`; `other` raises `ValueError`).
  - `render_day1(lead: dict, audit: dict, today: date) -> tuple[str, str, str]` (subject, body, variant).
  - `render_day4(lead: dict, audit: dict, original_subject: str) -> tuple[str, str]`.
  - `copy_problems(subject: str, body: str, *, allowed: set[str], max_words: int | None) -> list[str]`.
  - `RevenueTie` table `REVENUE_TIES: dict[str, dict[str, str]]` keyed industry then `india`/`intl` (exact sentences in spec section 7).

- [ ] **Step 1: Write the failing tests:**
  - `test_subject_is_brand_comma_one_thing_i_noticed` (`"Bloom Botanics, one thing I noticed"`, no dash).
  - `test_day1_body_shape`: greeting, "@bloombotanics", the observation verbatim, the stat, the revenue tie, the ask "Want me to send you what I found on your page?", sign off "Kshitij"; no "MMGA", no "call", no "calendly", no proof line.
  - `test_day1_at_most_100_words_for_every_industry_and_geography` with a 35 word observation and the longest stat.
  - `test_no_dash_anywhere_in_any_rendered_variant` (every industry x india/intl x day1/day4).
  - `test_uae_and_uk_sg_variants_have_no_indian_references` (`india`, `indian`, `whatsapp`, `crore`, `lakh`, `₹` absent).
  - `test_india_variant_mentions_india`.
  - `test_other_geography_cannot_render`.
  - `test_missing_observation_or_stat_is_reported` and `test_missing_vars_empty_when_complete`.
  - `test_stat_uses_only_recorded_numbers` (days since last post computed from the recorded date; followers formatted with commas; nothing else numeric).
  - `test_stat_choice_respected_and_falls_back_to_first_available`.
  - `test_proof_line_only_when_configured_and_word_for_word` (monkeypatch `config.OUTREACH_PROOF_LINE`), and `test_social_proof_line_never_used`.
  - `test_day4_subject_is_re_original_and_body_has_3_to_5_numbered_points` (8 findings -> 5 points ordered high to low; 3 findings -> 3).
  - `test_day4_body_text` contains "Just following up on this, sending over the breakdown regardless so it's useful either way.", "The full audit is attached as a PDF.", "If you want to talk about fixing any of this, happy to connect."
  - `test_copy_problems_catches_pricing_caps_subject_emoji_and_banned_phrases`.

- [ ] **Step 2: Run** `pytest test_outreach_copy.py -v` — expect failures.

- [ ] **Step 3: Implement** (pure functions; word count = `len(body.split())`).

- [ ] **Step 4: Run** `pytest test_outreach_copy.py test_outreach_audits.py -v`, then `pytest -q`.

- [ ] **Step 5: Commit** `git commit -m "feat(outreach): template engine with required brand_observation and instagram_stat, India and international day 1, day 4 breakdown copy"`

---

### Task 7: Outreach lead API, entry points, archive off target, queue (render + PDF)

**Files:**
- Create: `outreach/service.py`, `test_outreach_routes.py`
- Modify: `app.py` (routes), `importer/send_policy.py` (archived import leads refused)

**Interfaces:**
- Consumes: `outreach.store`, `outreach.leads`, `outreach.audits`, `outreach.copy`, `reporting.social_pdf.build_long_html`, `reporting_report.render_pdf`, `outreach_config.identity()` (Reply-To for the PDF CTA), `import_store.get_lead/archive`.
- Produces:
  - `outreach.service`: `create_from_payload(payload: dict) -> dict` (dedupe: an active lead with the same email or handle -> `FlowError(409, "duplicate")`), `create_from_import(import_lead_ids: list[int]) -> dict` (`{"created": [...], "skipped": [{"id", "reason"}]}`), `update_fields(lead_id, fields) -> dict` (unqueues a queued lead), `queue_blockers(lead_id, today) -> list[str]`, `async queue(lead_id, today) -> dict` (renders, builds and stores the PDF, sets `queued`), `unqueue(lead_id) -> dict`, `off_target_preview() -> dict` (`{"import": [...], "outreach": [...]}` each `{"id", "name", "reason"}`), `archive_many(items: list[dict]) -> dict`, `FlowError(status_code, detail)`.
  - PDF stored at `data/outreach/pdfs/<lead_id>-<sha256[:12]>.pdf`, `pdf_sha256` saved.
  - Routes (all auth; list/get 120/60s, writes 30/60s, queue 10/60s): `GET /api/outreach/leads?status=&geography=&include_archived=`, `POST /api/outreach/leads`, `POST /api/outreach/leads/from-import`, `GET /api/outreach/leads/{id}`, `PATCH /api/outreach/leads/{id}`, `POST /api/outreach/leads/{id}/archive {"reason"}`, `POST /api/outreach/leads/{id}/unarchive`, `POST /api/outreach/leads/{id}/queue`, `POST /api/outreach/leads/{id}/unqueue`, `GET /api/outreach/leads/{id}/pdf`, `POST /api/outreach/archive-off-target {"dry_run": bool, "items": [...]}`, `GET /api/outreach/meta` (industries, geographies, revenue bands, archive reasons, statuses).
  - `send_policy.check_import_send`: an archived import lead -> `SendBlocked(409, "This lead is archived (off target) and cannot be sent.")`.

- [ ] **Step 1: Write the failing tests:**
  - `test_create_from_social_payload_scores_and_sets_status` (payload shaped like the Social result: `auto_snapshot.profile` and `issues`).
  - `test_create_without_handle_is_needs_research_and_cannot_queue`.
  - `test_duplicate_email_or_handle_409`.
  - `test_create_from_import_maps_geography_and_skips_archived_and_suppressed`.
  - `test_queue_blocked_reasons`: archived, no handle, bad industry, geography other, revenue over_50cr, score 3, no manual audit, empty observation, fewer than 3 findings, suppressed email — each returns 409 with that reason in `blockers`.
  - `test_queue_renders_copy_and_builds_pdf` (fake `render_pdf` returning `b"%PDF-1.4 fake"`; lead `queued`, `subject_1` set, file exists and sha matches; the HTML passed to the renderer contains the manual why text and the outreach Reply-To, and not "mmga.agency" as the contact address).
  - `test_patch_on_queued_lead_unqueues_and_removes_rendered_copy`.
  - `test_off_target_preview_then_confirm_archives_and_nothing_is_deleted` (row counts unchanged).
  - `test_archived_import_lead_cannot_be_sent` (TestClient `/api/send` 409).
  - `test_routes_require_api_key`.

- [ ] **Step 2: Run** `pytest test_outreach_routes.py -v` — expect failures.

- [ ] **Step 3: Implement.** Routes are thin (`_outreach_call` helper mapping `FlowError`, like `_import_call` at `app.py:2369`); `queue` awaits `render_pdf` in the route.

- [ ] **Step 4: Run** `pytest test_outreach_routes.py test_import_send.py -v`, then `pytest -q`.

- [ ] **Step 5: Commit** `git commit -m "feat(outreach): lead API, add from Social/Full Audit/Import, archive off target with preview, queue renders day 1 and the audit PDF"`

---

### Task 8: Day 1 batch sender (one geography per batch, paced, claim before send)

**Files:**
- Create: `outreach/runner.py`, `test_outreach_runner.py`
- Modify: `app.py` (batch routes, lifespan reset), `storage/db.py` (none if v19 already holds `outreach_batches`; otherwise none)

**Interfaces:**
- Consumes: `outreach.store`, `send_guard.check` / `weekly_usage` / `daily_usage`, `emailer.get_sender`, `db.is_suppressed`, `db.has_genuine_reply_from`, `db.log_email`.
- Produces:
  - `outreach.runner.start_batch(lead_ids: list[int], *, sender=None, sleep=asyncio.sleep, rng=random.uniform) -> dict` (`{"started": bool, "batch_id": int}`; raises `FlowError(409, {"code": "mixed_geography"})`, `FlowError(409, {"code": "not_queued", "ids": [...]})`, `FlowError(429, {"code": "weekly_cap"|"daily_cap", "remaining": n})`, `FlowError(409, {"code": "batch_running"})`).
  - `outreach.runner.progress() -> dict` (`{"running", "batch_id", "geography", "sent", "failed", "pending", "current", "next_send_at"}`), `cancel() -> dict`, `reset_interrupted() -> int` (`sending_1` -> `failed`, error "Interrupted while sending. Check History before retrying.").
  - `_send_one(lead_id: int, batch_id: int, sender) -> str` returning `sent | skipped:<reason> | failed:<error> | stopped:<code>`.
  - On success: `email_history` row (variant from `variant_1`, real Message-ID, sender address); lead `status='sent_1'`, `touch1_sent_at`, `touch1_message_id`, `touch1_history_id`, `touch2_due_at` (10:00 IST day 4 as naive UTC), `batch_id`.
  - Routes: `POST /api/outreach/batches {"lead_ids": [...]}` (5/60s), `GET /api/outreach/batches/progress` (300/60s), `POST /api/outreach/batches/cancel` (10/60s). Lifespan calls `outreach_runner.reset_interrupted()`.
  - `db.log_email` gains a `return` of the new row id (`cursor.lastrowid`); existing callers ignore it.

- [ ] **Step 1: Write the failing tests** (fake sender recording sends; `sleep` fake recording delays; `real_send_guard` where caps are tested):
  - `test_mixed_geography_batch_refused_before_anything_is_sent`.
  - `test_batch_larger_than_weekly_remaining_refused` (28 sent this week, 3 leads -> 429 `remaining 2`).
  - `test_sends_in_order_with_jittered_gaps_between_not_after_last` (delays within 60..240, count = n-1).
  - `test_each_send_rechecks_gates`: a lead suppressed after the batch started is skipped; a lead that replied meanwhile is skipped and set `replied_manual`; pause flipped mid batch stops the batch and leaves the rest `queued`.
  - `test_claim_before_send_prevents_double_send` (two `_send_one` calls on the same lead -> one send).
  - `test_transport_error_marks_failed_with_message`.
  - `test_success_logs_history_and_sets_touch2_due_day4_10am_ist` (sent Wed 2026-11-18 05:00 UTC -> due `2026-11-21 04:30` UTC).
  - `test_reset_interrupted_marks_sending_leads_failed`.
  - `test_only_one_batch_at_a_time`.

- [ ] **Step 2: Run** `pytest test_outreach_runner.py -v` — expect failures.

- [ ] **Step 3: Implement** with one module level `asyncio.Task` and a lock (pattern of `importer/audit_runner.py`); sends run in `asyncio.to_thread(sender.send_email, email, subject_1, body_1, send_kind="first_touch")`.

- [ ] **Step 4: Run** `pytest test_outreach_runner.py -v`, then `pytest -q`.

- [ ] **Step 5: Commit** `git commit -m "feat(outreach): day 1 batch sender, one geography per batch, paced 60 to 240 s, gates rechecked before every send"`

---

### Task 9: Day 4-5 follow-up with the PDF, replies stop touches, scheduler swap, in-app reply poller

**Files:**
- Create: `outreach/sequence.py`, `test_outreach_sequence.py`
- Modify: `emailer/base_sender.py` (`send_followup_message`, attachment on follow-ups), `emailer/reply_checker.py` (call `outreach.store.mark_replied` / `mark_bounced`), `outreach/store.py` (`due_followups`, `mark_replied`, `mark_bounced`), `scheduler.py`, `app.py` (followup routes, lifespan poller)

**Interfaces:**
- Consumes: `outreach.copy.render_day4`, `outreach.audits.effective_audit`, `reply_checker.check_replies` summary `mailboxes`, `send_guard`, `db.log_email`.
- Produces:
  - `BaseSender.send_followup_message(self, to_email: str, subject: str, body: str, in_reply_to: str, *, pdf_path: str | None = None, pdf_name: str | None = None) -> str | bool` (Message-ID, or False when suppressed; raises on transport failure; guard `kind="followup"`); `_build_followup_message(..., pdf_path=None, pdf_name=None)` becomes `multipart/mixed` (alternative + `application/pdf`) only when a PDF is given, unchanged otherwise.
  - `outreach.store.due_followups(now_utc: datetime) -> list[dict]`, `mark_replied(email: str, *, at: str) -> int`, `mark_bounced(email: str) -> int`.
  - `outreach.sequence.run_due_followups(*, now: datetime | None = None, sender=None, check_replies_fn=None, sleep=time.sleep, rng=random.uniform) -> dict` (`{"skipped": "paused"|"weekend"|"reply_check_failed"|None, "sent": [...], "stopped": [...], "inactive": [...], "failed": [...], "deferred": [...]}`).
  - `outreach.sequence.followup_queue(now=None) -> list[dict]` (due and upcoming, for the UI).
  - Routes: `GET /api/outreach/followups` (120/60s), `POST /api/outreach/followups/run` (2/60s, runs in a background task, refuses while one runs), `GET /api/outreach/followups/last-run`.
  - `config.REPLY_POLL_MINUTES = 15`; lifespan task `_reply_poller()` runs `check_replies` in a thread every N minutes when the outreach IMAP is configured (N = 0 disables), never raising.
  - `scheduler.py`: remove the `run_batch_weekdays` and `run_followups_weekdays` jobs; add `outreach_followups_weekdays` (Mon-Fri 10:30 IST, `run_due_followups`); keep `check_replies_weekdays` and gate it on either mailbox being configured.

- [ ] **Step 1: Write the failing tests:**
  - `test_paused_sends_nothing`.
  - `test_reply_check_failure_on_outreach_mailbox_sends_nothing` (`check_replies_fn` returns `{"mailboxes": {"outreach": "error: x"}}`).
  - `test_weekend_sends_nothing` (Saturday IST).
  - `test_due_lead_gets_day4_threaded_with_pdf_and_becomes_inactive`: the sent message has `In-Reply-To` = touch 1 id, subject `Re: ...`, one `application/pdf` part whose bytes equal the stored file; history row variant `outreach-d4`, `followup_of` = touch 1 history id; lead `inactive`, `touch2_*` set.
  - `test_genuine_reply_stops_followup_and_tags_replied_manual` (reply inserted via `db.log_reply`).
  - `test_auto_reply_does_not_stop_followup`; `test_bounce_marks_bounced_and_sends_nothing`.
  - `test_pdf_changed_on_disk_marks_failed_without_sending`.
  - `test_more_than_9_days_after_touch1_marks_inactive_without_sending`.
  - `test_weekly_cap_defers_remaining` (`real_send_guard`).
  - `test_reply_checker_marks_outreach_lead_replied_manual` (end to end through `check_replies` with the fake IMAP from `test_reply_detection.py`).
  - `test_followup_without_pdf_is_unchanged` (existing `_build_followup_message` output structure identical when no PDF; `send_followup` still returns a bool).
  - `test_scheduler_no_longer_registers_old_drip_or_batch` (source check: no `run_followups`/`run_batch` job names; `outreach_followups_weekdays` present).
  - `test_reply_poller_disabled_when_minutes_zero_or_imap_missing`.

- [ ] **Step 2: Run** `pytest test_outreach_sequence.py -v` — expect failures.

- [ ] **Step 3: Implement** (claim `sent_1 -> sending_2` before sending; on transport error `failed` with the error; IST weekday via `zoneinfo`).

- [ ] **Step 4: Run** `pytest test_outreach_sequence.py test_reply_detection.py test_followup_sequence.py test_gmail_sender.py -v`, then `pytest -q`. If `test_followup_sequence.py` source checks assert the old scheduler wiring, update those assertions to the new job (the old drip is removed on purpose, spec section 8).

- [ ] **Step 5: Commit** `git commit -m "feat(outreach): day 4-5 follow-up with the audit PDF then Inactive, any reply stops touches, scheduler swaps the drip for it, in-app reply poller"`

---

### Task 10: Replies inbox backend (tags, snippet, unsubscribe) and weekly analytics (schema v25)

**Files:**
- Create: `outreach/analytics.py`, `test_outreach_replies.py`
- Modify: `storage/db.py` (v25, `log_reply` upsert, reply inbox queries), `emailer/reply_checker.py` (from name, snippet, mailbox label, lead id), `app.py` (routes)

**Interfaces:**
- Consumes: `email_replies`, `email_history`, `email_opens` (`db.get_open_summary`), `outreach_leads`, `db.add_suppression`, `db.get_co_recipients`.
- Produces:
  - v25 columns on `email_replies`: `from_name TEXT`, `snippet TEXT`, `tag TEXT DEFAULT ''`, `tagged_at DATETIME`, `seen_at DATETIME`, `outreach_lead_id INTEGER`, `mailbox TEXT`.
  - `db.log_reply(..., from_name: str = "", snippet: str = "", mailbox: str = "", outreach_lead_id: int | None = None)` using `INSERT ... ON CONFLICT(reply_message_id) DO UPDATE SET` the scan fields only (never `tag`, `tagged_at`, `seen_at`).
  - `REPLY_TAGS = ("hot", "follow_up", "not_now", "unsubscribe", "meeting_booked")`; `db.list_reply_inbox(filter: str = "all") -> list[dict]` (genuine replies only; joins company from history / outreach lead), `db.set_reply_tag(reply_id: str, tag: str) -> dict`, `db.mark_replies_seen(ids: list[str]) -> int`, `db.unread_reply_count() -> int`.
  - `reply_checker._snippet(body_text: str) -> str` (de-quoted, whitespace collapsed, 280 chars).
  - `outreach.analytics.weekly_table(*, weeks: int = 12, now: datetime | None = None) -> list[dict]` (`week_start_ist, sent, open_rate (None when tracking off), replies, positive_replies, meetings_booked, reply_rate`).
  - Routes: `GET /api/outreach/replies?filter=`, `POST /api/outreach/replies/tag {"id", "tag"}` (tag `""` clears), `POST /api/outreach/replies/seen {"ids"}`, `GET /api/outreach/replies/unread-count` (600/60s), `GET /api/outreach/analytics/weekly`.

- [ ] **Step 1: Write the failing tests:**
  - `test_v25_migration_rerunnable`.
  - `test_rescan_keeps_tag_and_seen` (log, tag, mark seen, log the same reply again -> tag and seen kept).
  - `test_snippet_is_dequoted_and_capped`.
  - `test_inbox_excludes_auto_replies_and_bounces_and_shows_company`.
  - `test_unsubscribe_tag_suppresses_sender_recipient_and_co_recipients_and_marks_lead` (`db.is_suppressed` true for each; lead `unsubscribed`).
  - `test_removing_unsubscribe_tag_keeps_suppression`.
  - `test_unknown_tag_rejected_422`.
  - `test_unread_count_drops_after_seen`.
  - `test_weekly_table_cohorts_replies_to_day1_week` (day 1 in week A, reply in week B -> counted in A).
  - `test_positive_and_meetings_counts`; `test_open_rate_none_when_tracking_off`.
  - `test_weekly_table_only_counts_outreach_variants`.

- [ ] **Step 2: Run** `pytest test_outreach_replies.py -v` — expect failures.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run** `pytest test_outreach_replies.py test_reply_detection.py test_open_tracking.py -v`, then `pytest -q`.

- [ ] **Step 5: Commit** `git commit -m "feat(outreach): replies inbox with tags and snippets, unsubscribe tag suppresses, weekly analytics (schema v25)"`

---

### Task 11: Frontend Outreach tab: queue, lead and audit editor, batch send, follow-ups; entry buttons

**Files:**
- Create: `frontend/src/OutreachView.jsx`, `frontend/src/outreachApi.js`, `test_outreach_view_source.py`
- Modify: `frontend/src/App.jsx` (nav button + view + "Add to outreach" on the Instagram result block in `renderSocialAuditResult`, used by Social and Full Audit), `frontend/src/ImportView.jsx` ("Send to outreach" for selected leads; archived filter)

**Interfaces:**
- Consumes: every `/api/outreach/*` route from Tasks 5, 7, 8, 9; `/api/sending/status`.
- Produces:
  - `outreachApi.js`: `listLeads(params)`, `getLead(id)`, `createLead(payload)`, `createFromImport(ids)`, `patchLead(id, fields)`, `archiveLead(id, reason)`, `unarchiveLead(id)`, `queueLead(id)`, `unqueueLead(id)`, `getAudit(id)`, `putAudit(id, audit)`, `uploadScreenshot(id, file, caption, finding)` (FileReader -> base64), `screenshotUrl` via axios blob, `startBatch(ids)`, `batchProgress()`, `cancelBatch()`, `followups()`, `runFollowups()`, `offTargetPreview()`, `archiveOffTarget(items)`, `describeSendError(err) -> string` (423 / 409 / 429 codes to plain sentences).
  - `OutreachView` sections: status filter chips (Needs Research, Ready, Queued, Sent, Inactive, Replied - Manual, Archived), geography filter (required before "Send batch" is enabled; selection limited to one geography), lead drawer (fields, checkboxes, score with the five criteria, blockers list, rendered day 1 preview with word count, PDF download), manual audit editor (observation with live word count and dash warning, numbers form, findings list with severity/label/detail/why/fix, screenshot upload and thumbnails, stat picker), batch progress line with Stop, "Follow-ups due" list with "Send due follow-ups", "Archive off target" preview dialog.
  - Help entry in `HELP_CONTENT` for `outreach`.

- [ ] **Step 1: Write the failing source tests** (`test_outreach_view_source.py`):
  - `test_nav_has_outreach_tab_and_renders_view`.
  - `test_add_to_outreach_button_on_instagram_result` posts `/api/outreach/leads` with `auto_snapshot`.
  - `test_import_view_has_send_to_outreach`.
  - `test_send_batch_disabled_unless_single_geography_and_all_queued`.
  - `test_audit_editor_posts_put_audit_and_shows_problems_from_422`.
  - `test_send_errors_use_describe_send_error` (all `catch` blocks in `OutreachView.jsx` that follow a send call use it).
  - `test_no_dashes_in_user_facing_copy_strings_written_in_outreach_view` (string literals that end up in emails: none; the view only shows server rendered copy).

- [ ] **Step 2: Run** `pytest test_outreach_view_source.py -v` — expect failures.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run** `pytest test_outreach_view_source.py -v`, `pytest -q`, `cd frontend && npm run lint && npm run build`. Manual walk-through on a local server with a fake sender (paused banner visible; add a lead from a fake Social result; write an audit; queue; start a batch with the fake transport).

- [ ] **Step 5: Commit** `git commit -m "feat(ui): Outreach tab with lead and audit editor, batch send by geography, follow-ups due; add to outreach from Social, Full Audit and Import"`

---

### Task 12: Frontend Replies inbox, weekly analytics table, new reply badge

**Files:**
- Create: `frontend/src/RepliesPanel.jsx`, `test_replies_panel_source.py`
- Modify: `frontend/src/OutreachView.jsx` (Replies and Analytics sub-tabs), `frontend/src/App.jsx` (badge on the Outreach nav button, 60 s poll of `/api/outreach/replies/unread-count`, toast when it rises)

**Interfaces:**
- Consumes: Task 10 routes.
- Produces: `RepliesPanel` (filters All / Unread / Untagged / each tag; rows with sender name, email, company, snippet, timestamp, sentiment hint, tag select Hot / Follow-up / Not Now / Unsubscribe / Meeting booked, "Mark seen"; Unsubscribe asks `window.confirm` first and explains that removing the tag later does not unsubscribe them back); analytics table with the six brief columns plus reply rate and a "above 10%" mark, "not tracked" for open rate when null.

- [ ] **Step 1: Write the failing source tests:** `test_badge_polls_unread_count_every_60s`, `test_tag_options_match_backend_tags`, `test_unsubscribe_tag_confirms_first`, `test_analytics_table_has_brief_columns` (Week, Sent, Open rate, Replies, Positive replies, Meetings booked), `test_open_rate_shows_not_tracked_when_null`.
- [ ] **Step 2: Run** `pytest test_replies_panel_source.py -v` — expect failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest -q`; `npm run lint && npm run build`; manual check with seeded `email_replies` rows.
- [ ] **Step 5: Commit** `git commit -m "feat(ui): replies inbox with tags, new reply badge, weekly outreach analytics"`

---

### Task 13: Documentation, changelog, env template, trial gate

**Files:**
- Modify: `CLAUDE.md` (new section 5.16 "Outreach rework", rows in section 4 for every new env var, section 9 tables v18 to v26, section 10 Outreach tab and banner, section 12 scheduler job change, section 13 changelog row dated 2026-11-17), `.env.example` (all `OUTREACH_*`, `MAIN_SENDING_DOMAINS`, `WEEKLY_SEND_*`, `LEGACY_COLD_SENDS`, `OUTREACH_PROOF_LINE`, `REPLY_POLL_MINUTES`), `test_docs_outreach.py`

**Interfaces:** none (docs). `test_docs_outreach.py`: every new `config.py` name added by this plan appears in `CLAUDE.md` section 4 and in `.env.example`; `CLAUDE.md` states "current schema version is **21**" (or the real max if renumbered).

- [ ] **Step 1: Write the failing test** `test_docs_outreach.py` as above.
- [ ] **Step 2: Run** it — fails.
- [ ] **Step 3: Write the docs.** Section 5.16 covers: the pause and what it covers (and how to resume), the outreach sender and readiness, the caps, the legacy cold guard, the Outreach tab and lead model, D5 assisted audit intake (endpoint shapes so a controller session can post audits, the copy rules a manual audit must pass), copy formula, sequence and statuses, replies inbox and poller, analytics, the user's out of app checklist (spec section 12), and the **trial gate (pending, needs user)** from spec section 13: seed inbox sends, reply stop check, a day 4 with PDF to a seed inbox, then the first 10 to 15 real sends in batches of at most 5 with the user reading each email, then one week of watching bounces and replies before using the full cap; scale only after a reply rate above 10%.
- [ ] **Step 4: Run** `pytest -q` (full suite green).
- [ ] **Step 5: Commit** `git commit -m "docs: CLAUDE.md outreach rework section, env vars, schema v18 to v26, changelog, trial gate"`

---

## Manual trial gate (not a code task; needs the user)

Nothing after Task 13 is "done" until the user has: configured the outreach domain and mailbox, warmed it up, resumed sending from the banner after "Test connection" passes, completed the seed inbox checks, and personally reviewed the first 10 to 15 real sends (spec section 13). Record the outcome in `CLAUDE.md` 5.16 under "Trial gate".
