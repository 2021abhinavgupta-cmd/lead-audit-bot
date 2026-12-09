"""
Configuration module — loads all environment variables using python-dotenv.
"""

import os
from dotenv import load_dotenv

load_dotenv()

# === AI API Keys ===
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
# Free-tier fallback (openrouter.ai, no credit card) — only used if the three
# paid providers above all fail or run out of quota.
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")

# Global AI switch (owner decision D8). OFF unless explicitly "true"/"1"/"yes":
# no AI provider request is made anywhere in the app, keys or not. AI routes
# answer 409 ai_disabled; the outreach flow needs no AI. See analyzer/ai_switch.py.
AI_CALLS_ENABLED = os.getenv("AI_CALLS_ENABLED", "false").strip().lower() in ("true", "1", "yes")

# === AWS Credentials (SES) ===
AWS_ACCESS_KEY = os.getenv("AWS_ACCESS_KEY")
AWS_SECRET_KEY = os.getenv("AWS_SECRET_KEY")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")

# === Email ===
FROM_EMAIL = os.getenv("FROM_EMAIL")

# Where replies should land, if that isn't the sending mailbox. Defaults to
# FROM_EMAIL, so leaving this unset changes nothing.
#
# The two are worth separating: cold email lands better when it comes from a
# named human than from a role address (marketing@, info@, sales@ are
# filtered harder), but the person whose name is on it isn't necessarily the
# person who should be reading the answers — or the one whose mailbox reply
# detection can log into. A Reply-To at the same domain is completely
# ordinary; pointing it at a different domain is not, and would look like a
# phishing pattern.
REPLY_TO_EMAIL = os.getenv("REPLY_TO_EMAIL") or FROM_EMAIL
# Secret copy of every outgoing email, so it lands in a mailbox you can open
# (SES never writes to a Sent folder). Added as an envelope recipient only, never
# as a header, so the lead cannot see it. Unset -> nothing changes.
BCC_EMAIL = (os.getenv("BCC_EMAIL") or "").strip()
# Other addresses found on the lead's own contact/about pages that are added to
# the same email's To line (enrichment/decision_maker.py:find_extra_recipients).
# 0 turns it off. Kept small on purpose: every extra recipient is another
# mailbox that can bounce or mark the mail as spam.
try:
    EXTRA_RECIPIENTS_MAX = max(0, int(os.getenv("EXTRA_RECIPIENTS_MAX", "2")))
except ValueError:
    EXTRA_RECIPIENTS_MAX = 2

# Which transport actually delivers the mail: "ses" (default) or "gmail".
# Gmail here means an authenticated Google Workspace mailbox over SMTP —
# Gmail treats mail from its own infrastructure differently from third-party
# ESP traffic, and this tool's leads are mostly Gmail inboxes. See
# emailer/gmail_sender.py for the two real constraints before switching.
EMAIL_PROVIDER = os.getenv("EMAIL_PROVIDER", "ses")

# Workspace mailbox used when EMAIL_PROVIDER=gmail. GMAIL_APP_PASSWORD is an
# App Password (https://myaccount.google.com/apppasswords), not the account
# password — creating one requires 2-Step Verification on the account.
GMAIL_USER = os.getenv("GMAIL_USER")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")

# Self-imposed daily ceiling for the Gmail transport. Google's own limit is
# far higher (2,000 external recipients/day on Workspace), but the risk being
# managed here is account suspension for bulk unsolicited mail, not the hard
# limit — so this stays deliberately low.
GMAIL_DAILY_CAP = int(os.getenv("GMAIL_DAILY_CAP", "40"))

# Embed a 1x1 tracking pixel in outgoing HTML so opens can be logged.
# OFF by default and deliberately so: a remote image in a first-touch email
# from an unknown sender is a spam signal, which is a real cost paid for a
# number that can't be trusted (Apple Mail pre-fetches every image, so opens
# read high; images-off readers register nothing, so they read low). Needs
# APP_BASE_URL set — a relative URL is meaningless inside an email.
# See emailer/tracking.py.
EMAIL_OPEN_TRACKING = os.getenv("EMAIL_OPEN_TRACKING", "false").strip().lower() in ("true", "1", "yes")

# === Reply detection (IMAP) ===
# The mailbox replies land in — every outgoing message sets Reply-To to
# FROM_EMAIL, so this is that mailbox regardless of which transport sent it.
# IMAP_PASSWORD must be an App Password for Gmail/Workspace, not the account
# password. Scanning is read-only (BODY.PEEK) and never marks mail as read.
IMAP_HOST = os.getenv("IMAP_HOST", "imap.gmail.com")
IMAP_USER = os.getenv("IMAP_USER")
IMAP_PASSWORD = os.getenv("IMAP_PASSWORD")

# How far back each scan looks. Generous by default: re-seeing a reply is a
# no-op (email_replies is keyed on the reply's own Message-ID), whereas a
# window shorter than the gap between scans loses replies permanently.
REPLY_LOOKBACK_DAYS = int(os.getenv("REPLY_LOOKBACK_DAYS", "30"))

# Public base URL of this deployment (e.g. "https://myapp.up.railway.app"),
# used to build a one-click HTTPS unsubscribe link for the List-Unsubscribe
# header (RFC 8058). If unset, outgoing emails still carry a mailto:
# unsubscribe fallback, just without one-click support.
APP_BASE_URL = os.getenv("APP_BASE_URL", "").rstrip("/")

# === Google Sheets ===
GOOGLE_SHEETS_ID = os.getenv("GOOGLE_SHEETS_ID")

# === Scraper API Keys ===
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY")
PAGESPEED_KEY = os.getenv("PAGESPEED_KEY")
APOLLO_API_KEY = os.getenv("APOLLO_API_KEY")

# YouTube Data API v3 key for the Social page's YouTube adapter. Enable
# "YouTube Data API v3" on the same Google Cloud project as PAGESPEED_KEY.
# Unset -> the YouTube adapter is a silent no-op (returns None), same
# pattern as the MCA lookup being inert without its key.
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY")

# === Instagram Credentials ===
IG_USERNAME = os.getenv("IG_USERNAME")
IG_PASSWORD = os.getenv("IG_PASSWORD")
# Persistent Playwright profile of the spare Instagram account used by the
# Social tab's session reader (scrapers/social/instagram_web.py). Log in once
# by hand with `python scripts/ig_login.py`. Relative paths resolve from the
# project root; data/ is gitignored, so the cookies never reach git. Absent or
# empty -> the reader uses the public logged-out page only.
IG_SESSION_DIR = os.getenv("IG_SESSION_DIR", os.path.join("data", "ig_session"))

# Reputation warm-up sending (warmup_send.py) — off by default so a deploy
# never starts sending warm-up mail on its own. When enabled and scheduler.py
# is running as its own Railway service (app.py's web service does NOT run
# scheduler.py — see CLAUDE.md §12), this fires once daily instead of relying
# on a local machine's Task Scheduler, which only runs while that machine is
# on. Fixed cron hour rather than a full expression, matching the simple
# daily-job pattern the rest of scheduler.py already uses.
WARMUP_ENABLED = os.getenv("WARMUP_ENABLED", "false").strip().lower() in ("true", "1", "yes")
WARMUP_HOUR = int(os.getenv("WARMUP_HOUR", "13"))  # 24h, Asia/Kolkata — matches the prior local 1:00 PM schedule

# === Limits & Settings ===
# Default dropped from 100 to 15 (2026-07-20) then raised to 50 (2026-07-20,
# same day) on explicit user request, ahead of any Postmaster Tools data
# confirming reputation was actually improving — a faster ramp than the
# originally recommended +20%/few days. Deliberately still overridable via
# env var — if DAILY_EMAIL_LIMIT is already set in Railway, this code
# default won't change production behavior until that's updated too.
DAILY_EMAIL_LIMIT = int(os.getenv("DAILY_EMAIL_LIMIT", "50"))

# Weekly cap across every send path (emailer/send_guard.py), counted from
# email_history; the week starts Monday 00:00 Asia/Kolkata. The owner can
# change it from the UI (app_settings `weekly_send_cap`, 1 to 500), which wins
# over this env value. The warning shows at floor(cap * 5 / 6) (25 of 30)
# unless WEEKLY_SEND_WARN is set explicitly.
WEEKLY_SEND_CAP_MIN = 1
WEEKLY_SEND_CAP_MAX = 500


def _env_int(name: str, default: int | None) -> int | None:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


WEEKLY_SEND_CAP = _env_int("WEEKLY_SEND_CAP", 30)
WEEKLY_SEND_WARN = _env_int("WEEKLY_SEND_WARN", None)   # None -> derived from the cap

# The old Dashboard / Import / Social / manual follow-up routes may only email
# someone who has genuinely replied; cold first touches go through Outreach.
# Agriculture and textile leads are never cold emailed, even when this is on.
LEGACY_COLD_SENDS = os.getenv("LEGACY_COLD_SENDS", "false").strip().lower() in ("true", "1", "yes")

# === Outreach sender (emailer/send_guard.py) ===
# Domains cold outreach must never be sent from (the agency's own domain and
# every subdomain of it). Comma separated. Never empty: a blank or malformed
# value falls back to the default instead of silently allowing every domain.
DEFAULT_MAIN_SENDING_DOMAINS = ("mmga.agency",)


def parse_main_sending_domains(raw) -> list[str]:
    """Normalise a comma separated string (or a list) of domains: trimmed,
    lower case, no leading "@" or surrounding dots, no empties, no repeats.
    An empty result falls back to DEFAULT_MAIN_SENDING_DOMAINS."""
    items = raw.split(",") if isinstance(raw, str) else list(raw or [])
    domains = []
    for item in items:
        d = str(item or "").strip().lower().strip(".").lstrip("@").strip().strip(".")
        if d and d not in domains:
            domains.append(d)
    return domains or list(DEFAULT_MAIN_SENDING_DOMAINS)


MAIN_SENDING_DOMAINS = parse_main_sending_domains(os.getenv("MAIN_SENDING_DOMAINS", "mmga.agency"))
# The mailbox on the separate outreach domain. Empty -> sending stays paused.
OUTREACH_FROM_EMAIL = (os.getenv("OUTREACH_FROM_EMAIL") or "").strip()
# When on (the default), every send must come From the outreach domain and
# never from a MAIN_SENDING_DOMAINS address.
OUTREACH_REQUIRED = os.getenv("OUTREACH_REQUIRED", "true").strip().lower() not in ("false", "0", "no")

# The outreach mailbox itself (emailer/outreach_config.py). Credentials live in
# env vars only (Railway variables); the UI shows readiness and can test the
# connection but never stores or returns a secret. The defaults that depend on
# another value (Reply-To and the SMTP/IMAP logins default to the From address,
# the IMAP password to the SMTP one, since a Workspace App Password works for
# both) are applied at call time by outreach_config.identity(), so these hold
# only what the environment actually set.
#   OUTREACH_PROVIDER: "smtp" (Google Workspace, Zoho, any SMTP host) or "ses".
OUTREACH_PROVIDER = (os.getenv("OUTREACH_PROVIDER") or "smtp").strip().lower()
OUTREACH_FROM_NAME = (os.getenv("OUTREACH_FROM_NAME") or os.getenv("YOUR_NAME") or "Kshitij Gupta").strip()
OUTREACH_REPLY_TO = (os.getenv("OUTREACH_REPLY_TO") or "").strip()
OUTREACH_SMTP_HOST = (os.getenv("OUTREACH_SMTP_HOST") or "smtp.gmail.com").strip()
try:
    OUTREACH_SMTP_PORT = int(os.getenv("OUTREACH_SMTP_PORT") or "587")
except ValueError:
    OUTREACH_SMTP_PORT = 587
OUTREACH_SMTP_USER = (os.getenv("OUTREACH_SMTP_USER") or "").strip()
OUTREACH_SMTP_PASSWORD = os.getenv("OUTREACH_SMTP_PASSWORD") or ""
OUTREACH_IMAP_HOST = (os.getenv("OUTREACH_IMAP_HOST") or "imap.gmail.com").strip()
OUTREACH_IMAP_USER = (os.getenv("OUTREACH_IMAP_USER") or "").strip()
OUTREACH_IMAP_PASSWORD = os.getenv("OUTREACH_IMAP_PASSWORD") or ""
LEAD_SOURCE = os.getenv("LEAD_SOURCE", "maps").lower() # options: maps, ecommerce, startups, b2b, agriculture, agriculture_gov

# Self-consistency: generate the audit copy twice and keep only the claims
# whose cited source line appears in BOTH runs. A claim the model invents
# tends not to survive a second independent sample, so agreement across runs
# is real evidence of grounding in a way a single low-temperature run isn't.
# Costs one extra AI call per lead (roughly doubles per-lead AI spend, which
# is fractions of a cent on Haiku/Flash) and adds a few seconds. Set
# AI_SELF_CONSISTENCY=false to disable.
AI_SELF_CONSISTENCY = os.getenv("AI_SELF_CONSISTENCY", "true").strip().lower() not in ("false", "0", "no")

# A draft's audit data is frozen at the moment it was generated, but drafts
# sit in the inbox until a human sends them — a site can be redesigned, fixed,
# or taken down in between, and the email would still cite the old findings as
# current fact. Past this many days /api/send refuses to send without an
# explicit acknowledgement, so stale claims need a deliberate decision rather
# than going out unnoticed. Set to 0 to disable the staleness gate entirely.
DRAFT_STALE_DAYS = int(os.getenv("DRAFT_STALE_DAYS", "7"))

# === CSV import outreach (2026-10-15) ===
# Physical postal address appended to every outgoing email's footer. CAN-SPAM
# requires one on commercial email to US recipients; nothing in an email body
# carried one before. Unset means emails are byte for byte what they were, and
# imported US leads cannot be sent (the send route returns 409 saying why).
MAILING_ADDRESS = os.getenv("MAILING_ADDRESS", "").strip()
# Pause import sending when the bounce rate across import-automation sends
# exceeds this many percent, once at least IMPORT_BOUNCE_MIN_SENT have gone out.
IMPORT_BOUNCE_PAUSE_PCT = float(os.getenv("IMPORT_BOUNCE_PAUSE_PCT", "5"))
IMPORT_BOUNCE_MIN_SENT = int(os.getenv("IMPORT_BOUNCE_MIN_SENT", "20"))

# Only audit and contact businesses that clear a minimum "established" bar.
# Two independent filters — the tool was drafting cold emails to businesses
# too new or too small to be worth the send.
#
# MIN_GOOGLE_REVIEWS — a Google Maps lead whose listing has a REAL review
# count below this is dropped at scrape time (scrapers/google_maps.py),
# before it costs anything downstream. A listing with NO review data at all
# (0, blank, or "N/A" — a brand-new listing, the free Playwright/OSINT
# fallback, or a non-Maps source with no review field) is NOT dropped:
# absence of review data is "unknown", not "small", same principle the rest
# of this codebase follows. Default 2000 is deliberately high — only large,
# well-established businesses clear it, so a typical local-niche search will
# return very few leads. Lower it (or set 0 to disable) if the pipeline
# should target ordinary neighbourhood businesses again.
#
# Was 2000 (deliberately high) from 2026-08-31 to 2026-09-08 -- live-reported
# to make the fast Places API path return 0 leads for essentially every
# ordinary niche search (a wedding planner practically never has 2000 Google
# reviews), forcing a fallback to the slow free scraper on nearly every
# search; that fallback shares a global Playwright semaphore(1) with every
# in-progress audit, so it could sit queued behind one for minutes with the
# button showing nothing but a spinner. Reset to 0 (disabled) on explicit
# request so ordinary local businesses -- this tool's actual target -- search
# normally again. Set it back above 0 to target only large, well-established
# businesses; an explicit Railway env var still overrides this code default.
MIN_GOOGLE_REVIEWS = int(os.getenv("MIN_GOOGLE_REVIEWS", "0"))
#
# MIN_BUDGET_TIER — after the site audit, analyzer/budget_signal.py rates the
# lead "unclear" / "growing" / "established" from every free signal already
# in hand (Google reviews, detected paid ad/marketing/payment tooling, a paid
# booking widget, Instagram reach, MCA company registration). A lead below
# this tier is skipped BEFORE the AI draft and the send — the audit still
# ran, but no email is written and nothing is queued. "growing" skips only
# "unclear" leads (a lead that showed zero signal of scale on every axis
# checked); "established" also skips "growing". Empty string disables it.
MIN_BUDGET_TIER = os.getenv("MIN_BUDGET_TIER", "").strip().lower()

# Only leads scoring BELOW this are contacted — above it the site is
# considered healthy enough not to be worth a cold email. Lives here rather
# than as a bare module constant in analyzer/ai_audit.py so it can be tuned
# per deployment like every other threshold. Note a partially-failed audit
# inflates the score (fewer detected flaws = higher score), which is exactly
# why should_contact() bypasses this entirely when partial_coverage is
# non-empty — see CLAUDE.md §8.
CONTACT_THRESHOLD = int(os.getenv("CONTACT_THRESHOLD", "70"))

# Re-check the drafted email's factual claims against the live site before the
# draft is accepted (analyzer/claim_verifier.py). Every other accuracy check
# reads the same audit data the drafting model read, so a claim that was wrong
# BEFORE the AI saw it — a mis-parsed phone number, a mis-probed link, a
# desktop measurement labelled as mobile — is invisible to all of them. This
# is the only check that goes back to the source, and it caught all three of
# those on a real lead. Costs one page fetch, up to 25 link probes and two
# PageSpeed calls per drafted lead, and no model tokens. Set to 0 to disable.
VERIFY_CLAIMS_LIVE = os.getenv("VERIFY_CLAIMS_LIVE", "1") not in ("0", "false", "False", "")

# Which copy variant outgoing emails use. Recorded on every send
# (email_history.variant) so reply rates can actually be compared — see
# db.get_variant_performance().
#   "classic" — every flaw the AI picked (3-4 paragraphs, ~220-260 words),
#               the original unevidenced "I've been helping brands..." line,
#               and a 10-minute-call ask. What was sent before 2026-08-09.
#   "short"   — the single most severe flaw only, and a lower-friction ask
#               (a list they receive, not a meeting they have to attend).
# "short" is a HYPOTHESIS about what converts better on cold email, not a
# measured fact — which is why both exist and the outcome is tracked instead
# of one silently replacing the other. Default switched "classic" -> "short"
# 2026-08-10: the founder independently reported the exact thing this
# module's own docstring already flagged as a risk — "the email is
# lengthy" — before any variant data existed to weigh in either direction.
# Given a live, specific complaint about length, defaulting to the
# ALREADY-BUILT shorter variant is the direct fix rather than waiting on
# data that was never being collected anyway (see CLAUDE.md §8: engagement
# tracking existed for weeks with every email structurally identical, so
# variant is what makes an outcome attributable to a decision at all).
# Override with EMAIL_VARIANT=classic to go back.
EMAIL_VARIANT = os.getenv("EMAIL_VARIANT", "short").strip().lower()

# data.gov.in's Open Government Data API — free, self-serve API key, no
# payment ever involved (register at https://data.gov.in, "My Account" ->
# "Generate API Key"). Feeds analyzer/mca_lookup.py: real financial data
# (paid-up/authorized capital) for companies registered with India's
# Ministry of Corporate Affairs, the strongest signal budget_signal.py can
# get, when it applies. It usually doesn't: sole proprietorships (very
# common for a single-location small business) have NO Ministry of
# Corporate Affairs record at all, so this only ever fires for leads
# registered as a Pvt Ltd/LLP. Unset by default — the lookup is skipped
# entirely (not attempted, not logged as a miss) until both this key AND
# MCA_COMPANY_MASTER_RESOURCE_ID are filled in.
DATA_GOV_IN_API_KEY = os.getenv("DATA_GOV_IN_API_KEY", "").strip()

# The specific dataset's resource ID on the OGD platform (the UUID that
# appears in https://api.data.gov.in/resource/<this>). Deliberately NOT
# hardcoded to a guessed value: resource IDs are catalog-specific and the
# data.gov.in catalog page could not be verified against a live session
# while this was written (returned 403 to an unauthenticated fetch). Find
# yours from your own data.gov.in account's Company Master Data resource
# page before setting this — a wrong ID means every lookup 404s and the
# feature silently never fires, which is safe (see mca_lookup.py's
# fail-closed design) but also silently useless until corrected.
MCA_COMPANY_MASTER_RESOURCE_ID = os.getenv("MCA_COMPANY_MASTER_RESOURCE_ID", "").strip()

# One line of real credibility placed just before the ask. The default copy
# ("I've been helping brands fix exactly these things") names no client, no
# result and no number — a stranger asserting competence, which carries
# roughly no weight. Set this to something specific and TRUE, e.g.
# "I did this for two dental clinics in Pune last month — both are now
# loading in under 2s." Left unset, the original generic line is used.
SOCIAL_PROOF_LINE = os.getenv("SOCIAL_PROOF_LINE", "")

# === Outreach copy (outreach/copy.py, owner decisions D1 and D2) ===
# One real, checkable client result, placed word for word before the day 1
# ask. Empty (the default) means no proof line at all: no result or benchmark
# claim goes out until the owner supplies a real one (D1). SOCIAL_PROOF_LINE
# above is never used in outreach copy. The line still has to pass the copy
# rules (no dashes, no "3x", no pricing words) and the 100 word limit.
OUTREACH_PROOF_LINE = (os.getenv("OUTREACH_PROOF_LINE") or "").strip()
# The name every outreach email is signed with. No agency name (no MMGA intro).
OUTREACH_SIGN_OFF = (os.getenv("OUTREACH_SIGN_OFF") or "Kshitij").strip()
# Attach the long client facing Instagram audit PDF to the day 4 follow-up
# (D2). The follow-up body carries the numbered findings either way, so it
# reads on its own when this is off.
# Owner decision 2026-11-23: the day 1 email carries the audit PDF too (the brief's
# D2 had the PDF only on the follow-up). Set false for the brief's original rule.
OUTREACH_DAY1_ATTACH_PDF = os.getenv("OUTREACH_DAY1_ATTACH_PDF", "true").strip().lower() not in (
    "false", "0", "no", "off")
OUTREACH_FOLLOWUP_ATTACH_PDF = os.getenv("OUTREACH_FOLLOWUP_ATTACH_PDF", "true").strip().lower() not in (
    "false", "0", "no")
# A manual audit older than this many days cannot be queued (or sent): the
# profile has moved on, so the observation and the numbers may no longer be
# true. Re-audit the lead instead.
OUTREACH_AUDIT_MAX_AGE_DAYS = _env_int("OUTREACH_AUDIT_MAX_AGE_DAYS", 14)
# Day 1 batches (outreach/runner.py): a random gap of this many seconds
# between two sends (none after the last one), so a batch never looks like a
# blast.
OUTREACH_SEND_GAP_MIN_S = _env_int("OUTREACH_SEND_GAP_MIN_S", 60)
OUTREACH_SEND_GAP_MAX_S = _env_int("OUTREACH_SEND_GAP_MAX_S", 240)
# A running batch's lease: its process refreshes outreach_batches.heartbeat_at
# every few seconds. Another process (a second app or a restart) treats the
# batch as live, refuses a new batch and leaves its leads alone until the
# heartbeat is older than this many seconds.
OUTREACH_BATCH_LEASE_S = _env_int("OUTREACH_BATCH_LEASE_S", 300)
# The day 4 follow-up (outreach/sequence.py) is due at 10:00 IST on day 4
# (day 1 = the IST date of the day 1 send) and may go out through the end of
# this day (owner decision 2026-11-18: day 5), weekdays 09:00 to 19:00 IST
# only. After it the lead goes Inactive without the follow-up. So a day 4 on a
# Saturday with day 5 on a Sunday means no follow-up at all (owner's choice).
# Never below 4.
OUTREACH_FOLLOWUP_LAST_DAY = max(4, _env_int("OUTREACH_FOLLOWUP_LAST_DAY", 5) or 5)
# The web app scans the reply mailboxes every this many minutes while the
# outreach IMAP mailbox is configured (app.py _reply_poller), so a reply tags
# its lead "Replied - Manual" within minutes. 0 turns the in-app poller off
# (the scheduler's 08:55 scan and the scan before every follow-up still run).
REPLY_POLL_MINUTES = _env_int("REPLY_POLL_MINUTES", 15)

# The web app also runs the outreach day 4 follow-up job itself (app.py
# _followup_job), at the scheduler's times (10:30 and 15:30 IST weekdays, busy
# runs retried every 15 minutes until 18:00), because the default laptop deploy
# (docker compose up -d) leaves the scheduler container off. The shared outreach
# lease means a scheduler running too can never double send. Default on.
OUTREACH_FOLLOWUPS_IN_APP = os.getenv("OUTREACH_FOLLOWUPS_IN_APP", "true").strip().lower() not in ("false", "0", "no")

# Probe a guessed contact address against its mail server before trusting it
# (enrichment/decision_maker.py). When a name comes from LinkedIn but no
# published address does, the tool builds "first.last@domain" and flags it
# is_guess=True — a human has to check it before sending. With this on, the
# tool instead opens an SMTP conversation with the domain's mail server
# (MAIL FROM:<>, RCPT TO:<guess>, read the response) and, only if the server
# confirms the mailbox exists AND the domain is not catch-all, returns it as
# a verified address needing no manual check.
#
# OFF by default, and the reason is the same sender-reputation concern the
# rest of this project is built around: RCPT probes from a datacenter IP can
# get that IP greylisted or, at volume, listed as a dictionary-attack source,
# which would hurt the real outreach. The implementation is deliberately
# gentle (empty MAIL FROM, one probe per pattern, a circuit breaker that
# stops for the rest of the run after a few blocks) but the safe default is
# still not to do it. Turn it on only from an IP you are willing to spend.
# An inconclusive or blocked probe never downgrades an address — it just
# leaves the guess flagged exactly as before.
VERIFY_EMAIL_SMTP = os.getenv("VERIFY_EMAIL_SMTP", "false").strip().lower() in ("true", "1", "yes")

# === API Auth ===
# Required header (X-API-Key) for all /api/* routes. If unset, the API is
# wide open — set this before deploying anywhere reachable from the internet.
API_KEY = os.getenv("API_KEY")
# A second, narrow key for the weekly headless outreach prep job (deploy/README.md).
# It is accepted only on the seven read/audit/queue routes and the prep lock route in app.py
# PREP_KEY_ROUTES and answers 403 everywhere else, so it can never send.
# Empty (the default) disables it.
OUTREACH_PREP_API_KEY = (os.getenv("OUTREACH_PREP_API_KEY") or "").strip()

# The prep lock (emailer/prep_lock.py): the weekly prep launcher turns it on
# with the prep key before starting claude and off after; while it is on no
# key can send or change sending, cap or delivery state (423 prep_running).
# It expires on its own after this many hours (default 10, kept 0.25 to 24),
# so a crashed launcher cannot lock the owner out for long.
OUTREACH_PREP_LOCK_HOURS = _env_float("OUTREACH_PREP_LOCK_HOURS", 10.0)

# "Audit with Claude" (outreach/live_audit.py): a per lead button that starts ONE
# headless Claude Code run on the machine running the app, with a visible
# browser, in the weekly prep job's single lead mode (same prompt, client, prep
# key, prep lock and deny rules). Off unless OUTREACH_LIVE_AUDIT=true; it needs
# the claude command (logged in), python and OUTREACH_PREP_API_KEY.
OUTREACH_LIVE_AUDIT = os.getenv("OUTREACH_LIVE_AUDIT", "false").strip().lower() in ("true", "1", "yes")
# playwright (default: the weekly job's Playwright MCP, a headed window) or
# chrome (the owner's own Chrome via the Claude in Chrome extension, best effort).
LIVE_AUDIT_BROWSER = (os.getenv("LIVE_AUDIT_BROWSER") or "playwright").strip().lower()
# The address the run's client uses to reach this app (default the local app).
LIVE_AUDIT_APP_URL = (os.getenv("LIVE_AUDIT_APP_URL") or "http://127.0.0.1:8000").strip()
# The model every Claude run uses (the weekly prep scripts read the same
# variable from their own environment; the live audit button reads it here).
PREP_CLAUDE_MODEL = (os.getenv("PREP_CLAUDE_MODEL") or "claude-sonnet-5-5").strip()
# Thinking effort for the audit runs: low | medium | high (medium keeps the 5 hour usage down).
PREP_CLAUDE_EFFORT = (os.getenv("PREP_CLAUDE_EFFORT") or "medium").strip().lower()
# Placeholder or test addresses on a lead (comma list of addresses, or @domain.tld
# for a whole domain; default none). A contact the audit found for the lead may
# replace one of these (and an empty email), never an address the owner typed.
OUTREACH_TEST_EMAILS = (os.getenv("OUTREACH_TEST_EMAILS") or "").strip()
# A run is stopped after this many minutes (and the sending lock released).
LIVE_AUDIT_MAX_MINUTES = _env_int("LIVE_AUDIT_MAX_MINUTES", 30)

# === CORS ===
# Comma-separated list of allowed origins, e.g. "https://myapp.up.railway.app".
# Unset -> "*" (fine for local dev; the frontend is same-origin in production
# since Railway serves it from the same FastAPI app, so this normally only
# matters if you're hitting the API from a separate frontend deployment).
_allowed_origins_raw = os.getenv("ALLOWED_ORIGINS", "")
ALLOWED_ORIGINS = [o.strip() for o in _allowed_origins_raw.split(",") if o.strip()] or ["*"]
