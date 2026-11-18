# Outreach rework: design

Date: 2026-11-17. Branch: `feat/outreach-rework`.
Inputs: the brief and the user's binding decisions D1 to D5 in `.superpowers/sdd/outreach-rework/brief-and-decisions.md` (D5 arrived mid-planning, see section 10). Plan: `docs/superpowers/plans/2026-11-17-outreach-rework.md`.

Every judgement call made by the planner (not stated by the brief or by D1 to D5) is marked **[JC]** and collected again in section 14.

---

## 0. Summary

The cold outreach program moves from "website accessibility audit, sent from mmga.agency, 300 per batch, drip of follow-ups" to "one hand checked Instagram observation, sent from a separate outreach domain, at most 30 a week, day 1 plus one day 4-5 follow-up carrying the long Instagram audit PDF, then stop".

Concretely:

1. A **global sending pause**, default ON, enforced at the single place every email passes through (`BaseSender`) and again at every route and scheduler job. It cannot be lifted until an outreach sender mailbox (plus IMAP) is configured on a domain that is not `mmga.agency`.
2. An **outreach sender** (SMTP or SES, own From / Reply-To / IMAP), which becomes the only sender the app will use.
3. A **weekly cap** of 30 (warning at 25, Monday 00:00 IST reset) next to the existing daily cap, counted over every send path.
4. A new **Outreach** surface (backend `outreach/` package + `outreach_leads` table + new `Outreach` tab). It is the only place a cold first touch can start. Social / Full Audit / Import become sources that feed it.
5. A **lead model** with industry (approved list), geography, Instagram handle (required, else Needs Research), revenue band, a 1 to 5 score (send blocked below 4), and archiving instead of deleting.
6. An **assisted audit intake** (D5): the real audit per lead is written by hand (by the Claude controller session in a real browser, or by the user) and posted through an authenticated API; the automatic audit is only a first filter.
7. A **template engine** with required `brand_observation` (hand written) and `instagram_stat` (computed from the numbers the auditor recorded); queueing is blocked while either is empty.
8. New **day 1 copy** (India and international variants, at most 100 words, no proof line per D1) and **day 4-5 follow-up copy** with the long Instagram audit PDF attached (D2), then the lead goes **Inactive**. Any reply stops all automated touches and tags the lead **Replied - Manual**.
9. A **Replies inbox** with manual tags (Hot / Follow-up / Not Now / Unsubscribe / Meeting booked), an in-app new reply badge, and Unsubscribe suppressing the address.
10. A **weekly analytics table** (week, sent, open rate if tracked, replies, positive replies, meetings booked).

---

## 1. Global sending pause (D4) — Task 1

### What exists today
There is no global stop. Mail leaves through these paths, each with its own (or no) gates:

| Path | Where | Gates today |
|---|---|---|
| Dashboard / Drafts / Agriculture / textile send | `app.py:1424` `POST /api/send` | daily cap `app.py:1440`, presend gate `app.py:1469`, review/stale gate `app.py:1480-1506` |
| Import send (text and designed) | same route, `import_lead_id` branch `app.py:1461`, `_prepare_import_send` `app.py:1394`, `importer/send_policy.py:37` | daily cap, bounce pause `send_policy.py:23`, CAN-SPAM, presend gate, claim before send `app.py:1566` |
| History manual follow-up | `app.py:1917` `POST /api/send-followup` | daily cap `app.py:1929`, presend gate `app.py:1941` |
| Social email send | `app.py:2121` `POST /api/social/send` | presend gate only. **No daily cap and no `email_history` row** (`app.py:2130-2144`) |
| Scheduler drip follow-ups | `scheduler.py:147-151` -> `main.py:257` `run_followups` -> `ses.send_followup` `main.py:280` | none (suppression only) |
| Scheduler batch | `scheduler.py:121-125` -> `main.py:206` `run_batch` | drafts only (`process_single_lead` returns `"drafted"`, `main.py:188`), but spends AI money and is "the weekday scheduler" |
| Warm-up | `scheduler.py:167-172` -> `warmup_send.py:105` | none |
| Legacy script | `send_approved.py:53` | none |

All of them end in `BaseSender.send_email` (`emailer/base_sender.py:790`), `send_designed_email` (`:866`) or `send_followup` (`:884`); the first two go through `_send_with_retry` (`:844`), the last calls `_transport_send` directly (`:909`).

### What changes
- New module `emailer/send_guard.py`. One function, `check(from_email, to_email, *, kind)`, raises `SendRefused(code, message, http_status)` when sending is not allowed. Task 1 checks: (a) paused, (b) `OUTREACH_REQUIRED` is on and the sender's From domain is a main domain or is not the configured outreach domain. Later tasks add the caps (Task 3).
- **Chokepoint:** `BaseSender.send_email`, `send_designed_email` and `send_followup` call `send_guard.check(self.from_email, to_email, kind=...)` before anything else. This covers every path in the table, including `warmup_send.py` and `send_approved.py`, which have no route. `send_followup` keeps its "returns False, never raises" contract (it prints the refusal and returns False).
- **Routes** call the guard first too (`_guard_send` helper in `app.py`), so the operator gets a clear HTTP answer instead of a transport error: `423 {"code": "sending_paused", "message": ...}`; sender problems `409 {"code": "main_domain_sender" | "outreach_sender_missing"}`. Applied to `/api/send` (before the daily cap check, before the import claim), `/api/send-followup`, `/api/social/send` (before its try block, which otherwise turns any exception into `{"sent": false}`).
- **Scheduler:** `main.run_batch` and `main.run_followups` return immediately (and print why) while paused. `run_batch` is checked even though it only drafts, because D4 names the weekday scheduler explicitly and it spends AI money on the old website hook.
- **State:** a new `app_settings` key/value table (schema **v18**; current max is v17 at `storage/db.py:330-338`). Key `sending_paused`. **A missing row means paused**, so a fresh database, a restored backup and the first boot after deploy are all paused without anyone running anything.
- **Toggle:** `GET /api/sending/status`, `POST /api/sending/pause {"paused": bool}`. Pausing always works. Unpausing returns `409 {"code": "outreach_not_ready", "problems": [...]}` while `send_guard.unpause_blockers()` is non-empty: no outreach From address, From domain equal to or a subdomain of a main domain (`MAIN_SENDING_DOMAINS`, default `mmga.agency`), no transport credentials, no IMAP credentials (the last two arrive in Task 2; in Task 1 the identity checks alone already keep it paused because no outreach address exists).
- **UI:** a new `frontend/src/SendingBanner.jsx`, rendered by `App.jsx` above `<main>` on every tab. Paused: a red full width bar "Sending is paused. Nothing is sent from any tab, the scheduler or follow-ups." plus a "Resume sending" button that is disabled and lists the blockers while there are any. Running: a slim bar with the outreach From address and (after Task 3) "N of 30 sent this week", amber from 25. A "Pause now" button is always there.
- **Tests stay green:** a new autouse fixture in `conftest.py` makes `send_guard.check` (and Task 3's `check_legacy_route`) a no op for every existing test; tests for the guard opt back in with `@pytest.mark.real_send_guard` (marker registered in `pytest.ini`). Callers must reach the guard as `send_guard.check(...)` (module attribute), never `from emailer.send_guard import check`, or the fixture cannot patch it.

### How D1 to D5 shape it
D4 is the whole reason: default ON, covers the scheduler and follow-ups, refuses to resume until the outreach mailbox plus IMAP exist and refuses the main domain. Doing it as Task 1 means nothing can leave from mmga.agency during the rest of the work.

**[JC]** The guard also blocks warm-up sends (`warmup_send.py`). Warm-up of the new domain should be done with the mailbox provider's or a dedicated warm-up service, outside the app. If the user wants the app's own warm-up job to run while cold sends stay paused, that is a small follow-up (an exemption for `kind="warmup"`), not built here.
**[JC]** HTTP 423 (Locked) for "paused", distinct from 429 (caps) and 409 (content/sender problems), so the frontend can tell them apart without parsing text.

---

## 2. Outreach sender and IMAP (M-01, M-06, D4) — Task 2

### What exists today
- One identity: `FROM_EMAIL` (`config.py:24`), `REPLY_TO_EMAIL` (`config.py:36`). `get_sender()` (`emailer/__init__.py:6`) picks SES or Gmail from `EMAIL_PROVIDER` (`config.py:55`).
- `SESSender` hardcodes `from_email=config.FROM_EMAIL` (`emailer/ses_sender.py:21`); `GmailSender` hardcodes `smtp.gmail.com:587` (`emailer/gmail_sender.py:36-37`) and `GMAIL_USER` (`:51`).
- `BaseSender.reply_to` always reads `config.REPLY_TO_EMAIL` (`base_sender.py:68`); From is a bare address (no display name).
- Reply detection reads ONE mailbox from `IMAP_HOST/USER/PASSWORD` (`config.py:83-85`, `reply_checker.py:333-335`).

### What changes
- New env vars (source of truth stays env vars, like every other credential in this codebase):
  `OUTREACH_PROVIDER` (`smtp` default, or `ses`), `OUTREACH_FROM_EMAIL`, `OUTREACH_FROM_NAME` (default `YOUR_NAME`, "Kshitij Gupta"), `OUTREACH_REPLY_TO` (default `OUTREACH_FROM_EMAIL`), `OUTREACH_SMTP_HOST` (default `smtp.gmail.com`), `OUTREACH_SMTP_PORT` (587), `OUTREACH_SMTP_USER` (default From), `OUTREACH_SMTP_PASSWORD`, `OUTREACH_IMAP_HOST` (default `imap.gmail.com`), `OUTREACH_IMAP_USER` (default From), `OUTREACH_IMAP_PASSWORD` (default the SMTP password, since a Workspace App Password works for both), `MAIN_SENDING_DOMAINS` (default `mmga.agency`), `OUTREACH_REQUIRED` (default true).
- New `emailer/smtp_sender.py`: `SMTPSender(BaseSender)`, a host/port/user/password generalisation of the Gmail transport (STARTTLS, same retry and error mapping). Covers Google Workspace, Zoho or any SMTP host. `GmailSender` is left as it is (its tests pin it).
- `BaseSender.__init__(from_email=None, *, from_name="", reply_to="")`: the From header becomes `formataddr((from_name, from_email))` when a name is given; `reply_to` returns the per-sender override first. The `List-Unsubscribe` mailto already follows `reply_to` (`base_sender.py:150`), so it moves to the outreach mailbox automatically.
- `SESSender.__init__(from_email=None, **kw)` so SES can send as the outreach address (the domain must be verified in SES by the user).
- New `emailer/outreach_config.py`: `identity()`, `readiness()` (`{"ready", "problems", "from_email", "domain", "provider", "imap_configured"}`), `build_sender()`, `test_connection()` (SMTP login + IMAP login and select, **sends nothing**).
- `get_sender()` returns the outreach sender whenever `OUTREACH_FROM_EMAIL` is set. When it is not set and `OUTREACH_REQUIRED` is on, it still returns the legacy sender, and the guard refuses every send (`outreach_sender_missing`). `app.py`'s module level `ses = get_sender()` therefore picks up the outreach identity on the next restart; env changes need a restart (as today).
- `send_guard.unpause_blockers()` adds `readiness()["problems"]`.
- `reply_checker.check_replies` scans a list of mailboxes: the outreach IMAP first, then the legacy `IMAP_*` one if set (replies to old mmga.agency sends still land there). One mailbox failing does not stop the other; the summary gains `mailboxes: {"outreach": "ok" | "error: ...", "legacy": ...}`. Own addresses (`reply_checker.py:357`) include the outreach From and Reply-To.
- `POST /api/sending/test-connection` (auth, 5/60s) returns `test_connection()`; the banner gets a "Test connection" button.
- Every `db.log_email(..., config.FROM_EMAIL, ...)` call (`app.py:~1653`, `app.py:1965`, `main.py:302`) logs the real sender's `from_email` instead.

### How the decisions shape it
D4: "configure the outreach sender (from address, SMTP/SES/Gmail creds, IMAP) and refuse to send from the main domain". Gmail is covered by `smtp` with the default Gmail host. M-06: IMAP for the outreach mailbox.
**[JC]** Credentials stay in env vars (Railway variables), not in SQLite through the UI; the UI shows readiness and can test the connection but cannot store secrets.
**[JC]** "Main domain" includes its subdomains (`mail.mmga.agency` is refused), because subdomains share the organisational domain's reputation.
**[JC]** Once an outreach sender exists, ALL mail (cold and warm, including the website PDF sent to someone who said yes) goes from it. Nothing is sent from mmga.agency by this app at all, which is the simplest reading of "Nothing goes out from mmga.agency".

---

## 3. Weekly cap and send policy (M-05) — Task 3

### What exists today
- Daily cap only: `DAILY_EMAIL_LIMIT` 50 (`config.py:139`), rolling 24 h count of `email_history` rows (`storage/db.py:383`), enforced in `/api/send` (`app.py:1440`) and `/api/send-followup` (`app.py:1929`) but not in `/api/social/send`, the drip, warm-up or `send_approved.py`.
- `/api/social/send` writes no `email_history` row, so it is invisible to History, to the cap and to reply matching.

### What changes
- `WEEKLY_SEND_CAP = 30`, `WEEKLY_SEND_WARN = 25`. Week = Monday 00:00 Asia/Kolkata (Sunday 18:30 UTC) to the next Monday. `send_guard.week_start_utc(now)`, `send_guard.weekly_usage(now)` -> `{"sent", "cap", "warn_at", "remaining", "warning", "blocked", "week_start_ist", "resets_at_ist"}`. New `db.count_emails_sent_since(utc_iso)`.
- `send_guard.check` refuses at 30 (`429 weekly_cap`) and at the daily cap (`429 daily_cap`), for every path through the chokepoint. The existing route daily checks stay (their message text is matched by `ImportView.jsx:333`).
- `/api/social/send` now logs to `email_history` (variant `social-email`), so it counts and its replies are matched.
- `/api/sending/status` returns `weekly` and `daily`; the banner shows "N of 30 this week" (amber at 25, red and "sending stops until Monday" at 30).
- **Legacy cold guard** (M-03, D3): `send_guard.check_legacy_route(to_email, *, sector="")`, called by `/api/send` (Dashboard/Drafts and Import), `/api/send-followup` and `/api/social/send`. With `LEGACY_COLD_SENDS=false` (default) these routes refuse (`409 legacy_cold_disabled`, message points to the Outreach tab) unless the recipient has a genuine reply on record (`db.has_genuine_reply_from(email)`). Sector `agriculture` or `textile` drafts are refused for anyone who has not replied even when `LEGACY_COLD_SENDS=true` (D3: Agriculture excluded from cold sends).

### Decisions
**[JC]** The weekly count is every `email_history` row since Monday IST (first touches, follow-ups, warm sends), not only rows from the outreach domain: after Task 2 everything is sent from the outreach domain anyway, and counting all rows is the conservative choice. Warm-up sends are not logged and so not counted (they are blocked by the pause anyway).
**[JC]** Follow-ups count against the 30. The cap protects domain reputation, and every message counts for that.
**[JC]** Legacy routes stay usable for warm contacts (someone who replied), so the website PDF report and website tools keep working, but they cannot start a cold conversation any more (M-03).

---

## 4. Where the new cold flow lives (M-03) — Tasks 4, 7, 11

### What exists today
Four separate flows each draft and send cold mail with their own copy: Dashboard/Drafts (website audit, `email_drafts`), Import (CSV, website homepage or designed screenshots, `import_leads`), Social (Instagram/FB/YT/LinkedIn audit, 180 to 250 word email, `analyzer/social_audit.py:511-528`, `social_drafts`), Full Audit (website + Instagram, nothing persisted). None persists a lead with industry, geography, score or sequence state; Social and Full Audit results live in React state only.

### Decision
A new **Outreach** tab backed by a new `outreach/` package and `outreach_leads` table is the **only** place a cold first touch can start.

- **Social tab and Full Audit tab** stay as discovery and first filter (D5): their Instagram result gets an "Add to outreach" button that posts the company, handle, website, email if known, and an `auto_snapshot` (profile numbers, issues, lead score) to `POST /api/outreach/leads`.
- **Import tab** stays as a list source: "Send to outreach" on selected import leads (`POST /api/outreach/leads/from-import`) copies name, email, organisation, domain, industry text and country (mapped to a geography). Most import rows have no Instagram handle, so they land as **Needs Research**.
- **Old website audit cold flow:** the Dashboard, Drafts, Agriculture, the Import send and the Social email send keep working as website and warm tools (audits, PDFs, drafts, sending to people who replied), but cannot cold email (section 3 legacy guard). The scheduler no longer drafts (`run_batch`) or drips (`run_followups`) (section 8).

**[JC]** Why the Outreach tab instead of extending `import_leads`: import rows are CSV shaped (batch id, Apollo fields, website homepage drafting, designed screenshot email) and their state machine and gates are built around that; the new lead needs Instagram, industry, geography, score, hand audit and a two step sequence. A separate table with its own state machine is easier to test and cannot silently change the Import tab's behaviour. **[JC]** Why not inside the Social tab: Social is already a 400+ line render block inside the 4,373 line `App.jsx`; a separate `OutreachView.jsx` (like `ImportView.jsx`) keeps changes reviewable.

---

## 5. Lead model, score, archive (M-02, D3) — Task 4

### What exists today
- `analyzer/social_audit.py:437` `lead_score(profile, issues, audience)` -> 0..100 strong/maybe/weak (recency, followers 500+, fixable issues, audience quality). Shown on the Social tab only.
- `import_leads` (schema v14, `storage/db.py:279`) has `industry` and `country` from the CSV; no archive concept; skipped leads use `status='skipped'`.
- Agriculture leads come from the Agriculture tab into browser state; textile is a sector tag (`CLAUDE.md` 5.12, 5.13).

### What changes
`outreach_leads` (schema **v19**) with: identity (`company`, `contact_name`, `contact_role`, `email`, `website`, `instagram_handle`), targeting (`industry`, `geography`, `revenue_band`, `sells_d2c`, `brand_visible`), provenance (`source` social|full_audit|import|manual, `source_ref`, `auto_snapshot_json`), scoring (`score`, `score_json`), workflow (`status`, `archived_reason`, `archived_at`, `last_error`), rendered copy (`subject_1`, `body_1`, `variant_1`, `pdf_path`, `pdf_sha256`, `queued_at`), sequence (`batch_id`, `touch1_sent_at`, `touch1_message_id`, `touch1_history_id`, `touch2_due_at`, `touch2_sent_at`, `touch2_history_id`, `replied_at`, `inactive_reason`). Plus `outreach_batches` and two archive columns on `import_leads` (`archived_reason`, `archived_at`).

- **Industry** (approved list only): `d2c_ecommerce` "D2C e-commerce (fashion, lifestyle, food, beauty, supplements)", `healthcare_aesthetics` "Healthcare & Aesthetics", `real_estate` "Real estate", `restaurants_fnb` "Restaurants & F&B", `edtech_coaching` "EdTech & coaching". "UAE D2C & lifestyle" and "UK/Singapore diaspora brands" are expressed as industry + geography, not separate industries **[JC]**.
- **Geography**: `india`, `uae`, `uk_sg`, `other` (labels India / UAE / UK-Singapore / Other). Import country maps: India -> india, United Arab Emirates -> uae, United Kingdom or Singapore -> uk_sg, else other.
- **Instagram handle required**: empty handle -> status `needs_research`; never queueable.
- **Revenue band** **[JC]**: `under_5cr` (contact the founder), `5_50cr` (marketing head), `over_50cr` (LinkedIn only: **blocked from cold email**), `unknown`. Added because the brief's contact-by-size rule says over 50 Cr gets no cold email.
- **Score 1 to 5** = number of the brief's five criteria met: (1) has Instagram (handle and a readable profile), (2) followers between 5,000 and 500,000, (3) posts regularly, (4) sells D2C, (5) brand/revenue visible. 0 when there is no handle. **Send and queue blocked below 4.**
  - Criteria 2 and 3 are computed from the effective numbers: the manual audit's recorded numbers when present (D5), else the automatic snapshot. "Posts regularly" = at least 4 posts in the last 30 days when that number is known **[JC]**; unknown never counts as met (same fail closed rule the Instagram auditor uses, `CLAUDE.md` 5.14 `activity_known`).
  - Criteria 4 and 5 are operator checkboxes (`sells_d2c`, `brand_visible`) **[JC]**: no automatic signal can say "sells D2C" reliably.
  - `analyzer/social_audit.lead_score` is reused only as an input shown next to it (the auto snapshot keeps it); the 1 to 5 score is a separate deterministic function in `outreach/leads.py` **[JC]**, because the brief's criteria differ (5K to 500K sweet spot vs 500+).
- **No mixed geographies per batch**: enforced when a batch is created (section 8), and `other` is never sendable (no approved copy variant) **[JC]**.
- **Archive, never delete (D3)**: `archived_reason` one of `b2b_manufacturer`, `agriculture`, `textile_exporter`, `it_services`, `no_consumer_instagram`, `other_off_target`; shown as "Archived: off target". Archived rows are excluded from default lists and from every send (outreach runner, follow-up engine, Import send via `send_policy`). Unarchive is allowed. Nothing is deleted. `POST /api/outreach/archive-off-target {"dry_run": true}` lists import and outreach leads whose industry or organisation matches off-target patterns; the user confirms the list (`dry_run: false` with the chosen ids) **[JC: preview then confirm, rather than auto archiving in a migration, because a keyword rule can mislabel and the user should see it first]**. The Agriculture tab stays; its leads cannot be cold sent (section 3).

---

## 6. Assisted audit intake (D5) — Task 5

### What exists today
The audit is fully automatic: `analyzer/social_audit.py:201` `audit_profile` (issues), `engagement_summary` (`:545`), `measured_facts` (`:563`), fed by the Instagram readers. The long client PDF (`reporting/social_pdf.py:394` `build_long_html`) takes `issues` and looks up fixed `WHY_TEXT` / `FIX_TEXT` by label (`why_for`/`fix_for`, `:172-176`, used at `:427-429`); unknown labels fall back to `GENERIC_WHY` / `GENERIC_FIX`.

### What changes
- `outreach_audits` table (schema **v20**): `lead_id`, `source` (`manual` | `auto`), `auditor`, `audited_on` (date), `brand_observation`, `findings_json` (list of `{severity, label, detail, why, fix}`), `numbers_json` (`followers`, `following`, `posts_count`, `posts_last_30_days`, `median_likes`, `median_comments`, `last_post_date`, plus `other` = list of `{label, value}` for any other number the auditor read), `screenshots_json` (list of `{file, caption, finding}`), `stat_choice`, timestamps. One row per lead per source (`UNIQUE(lead_id, source)`); an edit overwrites the manual row.
- `outreach/audits.py`: `validate_manual_audit(payload)` -> `(clean, problems)`; `save_manual_audit`; `get_audits(lead_id)`; `effective_audit(lead_id)` (manual if present, else the auto snapshot converted to the same shape, flagged `source="auto"`).
- **Copy rules on manual audits** (all hard, the save is refused with 422 and the list of problems): no dashes of any kind (`-` U+2010 to U+2015, U+2212) in `brand_observation`, labels, details, why or fix; no presend banned phrases (`importer/presend_gate.py:20`); no benchmark or result claims (`\d+\s*[x×]`, "guarantee", "ROI", "industry average", "on average", "benchmark") **[JC]** (D1); every number written in `brand_observation` and in finding `detail` must be one of the numbers the auditor recorded in `numbers_json` (comma and "K" forms normalised) or appear in the brand name or handle; `brand_observation` at most 35 words **[JC]** (keeps day 1 under 100 words); 1 to 8 findings, severity `high|medium|low`, every text field length capped.
- **API (authenticated, so the controller session can post audits):** `PUT /api/outreach/leads/{id}/audit` (manual audit JSON, 30/60s), `GET /api/outreach/leads/{id}/audit` (manual, auto and effective), `POST /api/outreach/leads/{id}/audit/screenshots` (JSON `{filename, caption, finding, content_base64}`, PNG or JPEG by magic bytes, at most 5 MB decoded, saved to `data/screenshots/outreach/<lead_id>/<sha256 prefix>.<ext>`), `GET .../audit/screenshots/{name}` (served with the API key, name validated against the stored list). Base64 JSON instead of multipart because `python-multipart` is not a dependency **[JC]**.
- **Long PDF accepts manual findings:** `build_long_html` uses an issue's own `why` / `fix` when present, else `why_for` / `fix_for` as today. `SocialPdfIssue` (`app.py:2868`) gains optional `why` and `fix` (max 1000 chars). Everything still goes through `html.escape`; the internal fields (lead score, audience quality, reader note, email) are still never rendered. Manual screenshots are **not** embedded in the PDF in this rework **[JC]** (the fixed A4 page height budget, `_PAGE_BODY_MM`, makes image placement a separate piece of work); they are stored and shown in the Outreach tab.
- **Queue requires a manual audit** **[JC]**: D5 says the automatic audit is "only a first filter", so a lead can be scored from the auto snapshot but cannot be queued until a `source="manual"` audit exists. The day 1 email and the PDF are always built from the manual audit.
- **UI:** the Outreach tab's lead drawer has an audit editor (observation, numbers, findings list with severity/label/detail/why/fix, screenshot upload and thumbnails, stat picker) that calls the same endpoints.

---

## 7. Template engine and copy (M-03, M-04, D1, D2) — Task 6

### What exists today
The social email is an AI written 180 to 250 word sales email with an MMGA intro and an optional `SOCIAL_PROOF_LINE` (`analyzer/social_audit.py:511-528`, `:534`). The website flow's copy is AI written from audit flaws (`base_sender.py:294`). The automated drip copy is `base_sender.py:507`. The presend gate catches unfilled `{{tags}}` (`presend_gate.py:16`).

### What changes
`outreach/copy.py`, pure and deterministic, **no AI call**:

- `REQUIRED_VARS = ("brand_name", "instagram_handle", "brand_observation", "instagram_stat")`. `missing_vars(lead, audit)` lists the empty ones; queueing is refused while any is empty (`409 missing_variables`).
- `stat_options(audit, today)` returns the factual stat sentences the recorded numbers allow, in this order: last post N days ago (when 21+ days), N posts in the last 30 days (when 3 or fewer), a typical post gets about L likes from F followers, the page has F followers. The auditor may pick one (`stat_choice`); default is the first. The engine's own derived number (days since the recorded last post date) is allowed because it is computed from a recorded value, never typed.
- `render_day1(lead, audit, today)` -> `(subject, body, variant)`; `variant` is `outreach-d1-india` for India, `outreach-d1-intl` for UAE and UK-Singapore **[JC: UK-Singapore uses the international variant]**; `other` raises.
- `render_day4(lead, audit, original_subject)` -> `(subject, body)`.
- `copy_problems(subject, body, allowed_numbers)` (shared with the audit validator): dashes, banned phrases, benchmark claims, numbers outside the allowed set, more than 100 words for day 1, ALL CAPS subject, "full service agency", pricing words (`price`, `pricing`, `cost you`, `rs`, `inr`, `aed`, `₹`) **[JC]**, emoji.

**Day 1 (India)** — subject `"{Brand}, one thing I noticed"` (comma, not the brief's dash):

```
Hi {first name, else "there"},

I spent some time on @{handle} this week. {brand_observation}

{instagram_stat}. {revenue tie, India, by industry}

Want me to send you what I found on your page?

Kshitij
```

Revenue ties (no invented numbers), India / international:
- D2C: "For Indian D2C brands most orders start in the DMs and on WhatsApp, so a gap like this usually shows up as sales that never begin." / "For brands that sell on Instagram most orders start in the DMs, so a gap like this usually shows up as sales that never begin."
- Healthcare: "For clinics in India most new patients message before they book, so a gap like this usually shows up as appointments that never get booked." / "Most new patients message a clinic before they book, so a gap like this usually shows up as appointments that never get booked."
- Real estate: "Most property enquiries in India now start with a DM, so a gap like this usually shows up as site visits that never get booked." / "Most property enquiries now start with a DM, so a gap like this usually shows up as viewings that never get booked."
- Restaurants & F&B: "For restaurants in India a lot of orders and table bookings start on Instagram, so a gap like this usually shows up as covers you never see." / "A lot of orders and table bookings start on Instagram, so a gap like this usually shows up as covers you never see."
- EdTech & coaching: "Most admissions enquiries in India now start with a DM, so a gap like this usually shows up as students who never enquire." / "Most course enquiries now start with a DM, so a gap like this usually shows up as students who never enquire."

No MMGA intro, no proof line (D1: `OUTREACH_PROOF_LINE` exists, default empty; when filled it is inserted word for word before the ask and the 100 word limit still applies; `SOCIAL_PROOF_LINE` is never used here), no call ask, no Calendly, no pricing, no emoji, no dashes, at most 100 words (checked on the rendered body). The micro-ask is the brief's first option; **[JC]** the second ("Happy to send a quick 2-minute breakdown, want it?") contains a dash in "2-minute" and is not used.

**Day 4-5 follow-up** (D2) — subject `"Re: {day 1 subject}"`, threaded with In-Reply-To/References to the day 1 Message-ID:

```
Hi {first name, else "there"},

Just following up on this, sending over the breakdown regardless so it's useful either way.

1. {finding label}. {finding detail}
2. ...
(3 to 5 points, the manual audit's findings ordered high to low)

The full audit is attached as a PDF.

If you want to talk about fixing any of this, happy to connect.

Kshitij
```

Attachment: the long client facing Instagram audit PDF (`reporting/social_pdf.py` long mode) built from the manual audit at queue time (section 8). **[JC]** fewer than 3 manual findings blocks queueing ("the day 4 breakdown needs at least 3 findings"), because the brief asks for a 3 to 5 point audit.
**[JC]** The mandated subject contains "noticed", which `analyzer/ai_audit.py:486` lists as a generic AI phrase. That list governs the AI drafted website emails only; the outreach copy is a fixed template and is not run through it.

---

## 8. Sending: queue, batches, 2-touch sequence (M-05, D2) — Tasks 7, 8, 9

### What exists today
Drip: `scheduler.py:147` runs `main.run_followups` (stage 1 and 2 of a Sheets based sequence, `base_sender.py:507`), plus reply check at 08:55 (`scheduler.py:135-140`) which marks the Sheet row so the drip skips it. `scheduler.py` only runs if deployed as its own Railway service (`CLAUDE.md` 12). `send_followup` returns a bool and never the Message-ID (`base_sender.py:884`), so a follow-up cannot be threaded against or logged with an id. Follow-ups carry no attachments (`_build_followup_message`, `:754`).

### What changes
**Queue (Task 7).** `POST /api/outreach/leads/{id}/queue` runs every gate (`outreach/leads.queue_blockers`: not archived, handle present, valid and not suppressed email, approved industry, geography not `other`, revenue band not `over_50cr`, score at least 4, manual audit present, required variables filled, at least 3 findings, copy rules pass), renders day 1 copy, builds the long PDF from the manual audit (`render_pdf(..., margin_mm=LONG_MARGIN_MM)`, sender e-mail = outreach Reply-To) and stores it under `data/outreach/pdfs/` with its sha256, then sets `status='queued'`. Any later edit to the lead or its audit puts it back to `ready` and clears the rendered copy and PDF (same rule as Import edits). `POST .../unqueue` does it by hand.

**Day 1 batches (Task 8).** `POST /api/outreach/batches {"lead_ids": [...]}`: all leads `queued`, **one geography only** (`409 mixed_geography`), count at most the weekly and daily remaining. It records an `outreach_batches` row and starts one background runner (`outreach/runner.py`, one at a time, the `importer/audit_runner.py` pattern). For each lead, right before sending: guard check (pause, sender, caps), not archived, not suppressed, no genuine reply on record, still `queued`; then claim `queued -> sending_1` (compare and set), send (no attachment on day 1), log `email_history` (variant from the render, `sender_email` = outreach From, the real Message-ID), set `touch1_*`, `touch2_due_at`, `status='sent_1'`. Transport error -> `failed` with the error. Gap between sends 60 to 240 s jittered (`main.py:202-203` values) **[JC]**. A cap hit stops the batch and leaves the rest `queued`. `GET /api/outreach/batches/progress`, `POST /api/outreach/batches/cancel`. On app start, leads stuck in `sending_1` become `failed` with "interrupted, check History before retrying" (the send may have gone out).

**Day 4-5 follow-up (Task 9).** `touch2_due_at` = 10:00 IST on day 4 (day 1 is the send date). `outreach/sequence.run_due_followups()`:
1. Paused -> do nothing.
2. Run the reply check; if the **outreach** mailbox scan failed, send nothing (fail closed: a reply might be unseen).
3. Only on IST weekdays, 09:00 to 19:00 IST, through the end of day 5 (`OUTREACH_FOLLOWUP_LAST_DAY=5`, owner decision 2026-11-18; was day 9): a day 4 on a Sunday goes out on Monday (day 5); a day 4 on a Saturday (day 5 a Sunday) gets no follow-up, the lead goes inactive.
4. For each due `sent_1` lead: a genuine reply since touch 1 -> `replied_manual`; a bounce -> `bounced`; suppressed -> `unsubscribed`; past day 5 (`OUTREACH_FOLLOWUP_LAST_DAY`) -> `inactive` with `inactive_reason="follow-up window missed"` **[JC]**; otherwise claim `sent_1 -> sending_2`, check the PDF file still matches its sha256 (else `failed`, "PDF missing, re-queue"), send the day 4 copy with the PDF attached and threaded to the day 1 Message-ID, log `email_history` (variant `outreach-d4`, `followup_of` = touch 1 history id), set `touch2_*` and **`status='inactive'`** **[JC: Inactive immediately after touch 2, since nothing automated follows; a later reply still flips it to Replied - Manual]**.
5. Weekly or daily cap reached -> stop, the rest stay due.

New `BaseSender.send_followup_message(to, subject, body, in_reply_to, *, pdf_path=None, pdf_name=None)` returns the Message-ID (or False when suppressed) and supports one PDF attachment; the old `send_followup` keeps its bool contract (pinned by `test_gmail_sender.py`).

**Reply stops automation.** `reply_checker.check_replies` calls `outreach.store.mark_replied(target_email, message_id, at)` for every genuine reply (not auto replies, not bounces): every non-archived outreach lead with that email in `sent_1`, `sending_2`, `inactive` becomes `replied_manual` ("Replied - Manual") and gets `replied_at`. Bounces set `bounced` on `sent_1` leads. The follow-up engine re-checks at send time too (belt and braces).

**Scheduler.** `scheduler.py` stops registering `run_batch` and `run_followups` (the 3 email drip and the website audit drafting, M-03 and "remove 5/7 email drips"); the functions stay in `main.py` (guarded by the pause) for manual use. New job `outreach_followups_weekdays` Mon to Fri 10:30 IST -> `run_due_followups`. The 08:55 reply check stays and now scans both mailboxes. Because the scheduler service may not be deployed (`CLAUDE.md` 12), the Outreach tab also has "Send due follow-ups" (`POST /api/outreach/followups/run`, background, same function) and the web app gets an in-process reply poller (section 9) **[JC]**.

---

## 9. Replies inbox and notification (M-06) — Tasks 10, 12

### What exists today
`email_replies` (v4, sentiment v8) stores sender, subject, flags, sentiment; the reply body is fetched only for sentiment and **deliberately never stored** (`reply_checker.py:412-425`). `log_reply` is `INSERT OR REPLACE` (`storage/db.py:498`). An explicit "unsubscribe" in the reply text suppresses (`reply_checker.py:428-436`). The History tab shows "replied" per sent row; replies are only checked by the manual button (`App.jsx:3692`) or the 08:55 scheduler job.

### What changes
- `email_replies` gains (schema **v25**; v21 and v22 are taken by Task 8: `email_history.delivery_status`, the batch lease and `reached_transport`; v23 by the Task 8 re-review `reached_transport` backfill; v24 by Task 9's stored day 4 copy) `from_name`, `snippet` (first 280 characters of the de-quoted plain text body) **[JC: reverses the "never stored" choice, minimally, because the brief asks for a snippet]**, `tag`, `tagged_at`, `seen_at`, `outreach_lead_id`, `mailbox`.
- `log_reply` becomes `INSERT ... ON CONFLICT(reply_message_id) DO UPDATE` of the scan fields only, so a rescan never wipes a tag or the seen flag (with `INSERT OR REPLACE` it would).
- Tags: `hot`, `follow_up`, `not_now`, `unsubscribe`, `meeting_booked` (labels Hot / Follow-up / Not Now / Unsubscribe / Meeting booked). Tagging `unsubscribe` adds the reply's sender and the original recipient (and co-recipients, `db.get_co_recipients`) to `email_suppressions` with reason `reply-tag-unsubscribe` and sets the outreach lead `unsubscribed`. Removing the tag does **not** remove the suppression **[JC]**. The suppression and lead changes are written before the tag (each retried while the database is locked; a failure leaves the reply untagged, `503 database_busy`), so the inbox never shows Unsubscribe without the suppression. A `check_delivery` lead keeps its status (the suppression already blocks any send). Snippets are stored as plain text and must be rendered as text, never as HTML.
- Routes: `GET /api/outreach/replies?filter=all|unread|untagged|<tag>&limit=50&offset=0` (paged, limit at most 200, with `total`; sender name, email, company, snippet, timestamp, tag, lead link, sentiment hint), `POST /api/outreach/replies/tag {"id": ..., "tag": ...}` (the id is the reply's Message-ID, so it travels in the body; `""` clears the tag; an unknown tag is `422 unknown_tag`; tagging also marks the reply seen), `POST /api/outreach/replies/seen {"ids": [...]}`, `GET /api/outreach/replies/unread-count` (600 per 60 s).
- A rescan keeps the first recorded timestamp and never replaces a stored snippet, name, sentiment, mailbox or lead id with an empty one (a body fetch that failed this time). Replies recorded before v25 start out seen (they were already visible in History).
- **Notification:** the navbar shows an "Outreach" badge with the unread reply count, polled every 60 s; a new count above the last seen one also shows a small in-app toast. **[JC]** The web app runs `check_replies` itself every `REPLY_POLL_MINUTES` (default 15, 0 turns it off) in a lifespan background task when the outreach IMAP is configured, so replies (and therefore "stop the sequence") do not depend on the separate scheduler service.
- The existing History tab keeps working unchanged.

---

## 10. D5 summary (assisted, hand made audits)
D5 changes three things relative to the brief: the audit that feeds the email and PDF is hand written (section 6), the automatic audit is only a first filter (it feeds the score and the "Add to outreach" snapshot), and the manual audit must pass the same copy rules as the email (no dashes, no numbers the auditor did not record). It is one task (Task 5) placed after the lead store and before the template engine, so the engine is written against the manual audit shape from the start.

---

## 11. Weekly analytics — Tasks 10, 12

### What exists today
`db.get_variant_performance()` (`storage/db.py:884`) groups sends by copy variant (sent, replied, opened, bounced) with a minimum sample flag; the History tab shows it.

### What changes
`outreach/analytics.weekly_table(weeks=12, now=None)` -> rows `{week_start_ist, sent, tracked_sends, opened, open_rate, replies, positive_replies, meetings_booked, reply_rate, positive_reply_rate}`, newest first, weeks with no sends included, for outreach sends only (variants `outreach-d1-*`; a reply to the day 4 counts for its day 1; rates are fractions, `reply_rate` null for a week with no sends).
- `sent` = day 1 sends in that week; replies, positives and meetings are attributed to the week of the lead's day 1 send (cohort) **[JC]**, so a week's reply rate is comparable with the brief's "scale only after >10% reply rate".
- `open_rate` = tracked day 1 sends with any non automated open / `tracked_sends`, where a tracked send is one that really carried the pixel (`email_history.open_tracked`, schema **v26**, set at log time from `emailer/tracking.was_embedded`; older rows are unknown and never tracked). `null` (shown "not tracked") for a week with no tracked send, whatever the setting is now. Labelled directional.
- A reply matched to a day 1 only by address counts only when it was recorded at or after that day 1 send.
- `replies` = distinct leads with a genuine reply; `positive_replies` = tagged Hot, Follow-up or Meeting booked **[JC]**; `meetings_booked` = tagged Meeting booked. `reply_rate` and `positive_reply_rate` divide by all day 1 sends of the week (`sent`), `null` when there are none.
- `GET /api/outreach/analytics/weekly`; the Outreach tab shows the table with a "reply rate above 10%" indicator per week.

---

## 12. What the user must do outside the app
1. **Buy the outreach domain** (a close variant of the brand, not a subdomain of mmga.agency).
2. **Create the mailbox** on it (Google Workspace or Zoho), with a real person name (Kshitij Gupta).
3. **DNS:** SPF, DKIM (from the mailbox provider), DMARC (`p=none` with reporting first, tighten later), MX. If SES is used instead, verify the domain in SES and set its DKIM records.
4. **Warm up for 2 to 3 weeks** with the provider's or an external warm-up service (the app's warm-up job stays paused, section 1).
5. **Create an App Password** (2-Step Verification on) for SMTP and IMAP.
6. **Set Railway variables** (`OUTREACH_*`, `MAIN_SENDING_DOMAINS` if more than mmga.agency, `WEEKLY_SEND_CAP` only to lower it) and redeploy; then use "Test connection" and only then "Resume sending".
7. Set `MAILING_ADDRESS` and `APP_BASE_URL` so every cold email carries an address and a one click opt out (recommended for UK and UAE recipients too, required for US).
8. Register the domain in **Google Postmaster Tools**.
9. **Run the off-target archive preview** and confirm it.
10. **Per lead:** confirm industry, geography, revenue band, "sells D2C" and "brand visible"; have the manual audit written (D5: the Claude controller session in a real browser, or the user) including the hand written `brand_observation`; give the controller session the deployment URL and API key through its environment, never in the repo.
11. **Trial gate:** the first 10 to 15 real sends are done with the user watching (section 13).
12. Supply a real, checkable result later if a proof line is wanted (D1, `OUTREACH_PROOF_LINE`).
13. Optionally deploy the scheduler as its own Railway service (`SERVICE_ROLE=scheduler`); the in-app poller and the "Send due follow-ups" button work without it.

---

## 13. Trial gate (manual, needs the user)
Before any batch beyond the first: (a) send day 1 to two seed inboxes the user owns (Gmail and Outlook) through the real outreach sender and check From name, Reply-To, unsubscribe header, footer, rendering and that nothing references mmga.agency as the sender; (b) reply from a seed inbox and confirm it appears in the Replies inbox within one poll, the lead flips to Replied - Manual, and no day 4 goes out; (c) let one seed lead reach day 4 and check threading and the PDF; (d) first 10 to 15 real sends in batches of at most 5, one geography each, with the user reading every email before it is queued; (e) watch bounces and replies for a week before the cap is used fully; scale only after a reply rate above 10% (brief, Week 4+).

---

## 14. Judgement calls to check (all made by the planner)
1. Warm-up job blocked by the pause; warm-up done outside the app.
2. 423 for paused, 429 for caps, 409 for content and sender problems.
3. Outreach credentials in env vars only; UI shows readiness and tests the connection.
4. Subdomains of mmga.agency count as the main domain.
5. All mail (cold and warm) goes from the outreach sender once configured.
6. Weekly count = every logged send since Monday IST (not just outreach rows); follow-ups count.
7. Legacy routes may only send to people who replied (`LEGACY_COLD_SENDS=false`), agriculture and textile never cold.
8. New Outreach tab and table rather than extending Import or Social.
9. UAE D2C and UK/Singapore diaspora expressed as industry + geography.
10. Revenue band field; over 50 Cr blocked from cold email.
11. "Posts regularly" = 4+ posts in 30 days; "sells D2C" and "brand visible" are operator checkboxes.
12. Geography `other` is never sendable; UK-Singapore uses the international (UAE) copy.
13. Off-target archive by preview then confirm, not automatic.
14. Queue requires a manual audit (D5 "first filter" read strictly).
15. Manual audit numbers rule: only recorded numbers in hand written text; observation at most 35 words; at least 3 findings to queue.
16. Manual screenshots stored and shown, not embedded in the PDF yet.
17. Screenshot upload as base64 JSON (no new dependency).
18. Pricing, benchmark and emoji words blocked in outreach copy; the "2-minute" micro-ask variant not used.
19. Day 1 gap 60 to 240 s, sent by a server side runner.
20. Day 4 at 10:00 IST, weekdays only, skipped and marked inactive after day 5 (`OUTREACH_FOLLOWUP_LAST_DAY=5`, owner decision 2026-11-18; was day 9); Inactive immediately after touch 2.
21. In-process reply poller every 15 minutes in the web app.
22. Reply snippet (280 chars) is now stored.
23. Removing the Unsubscribe tag does not unsuppress.
24. Positive replies = Hot, Follow-up, Meeting booked; analytics by day 1 cohort week.
25. `run_batch` and `run_followups` unscheduled (kept as functions, paused).
