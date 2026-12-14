import json
import re
import sqlite3
import os
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DB_DIR, "database.sqlite")

def init_db():
    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Cost Logs Table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS cost_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        category TEXT NOT NULL,
        cost REAL NOT NULL,
        description TEXT
    )
    """)
    
    # Email History Table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS email_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        company TEXT,
        website TEXT,
        target_email TEXT,
        sender_email TEXT,
        subject TEXT,
        body TEXT
    )
    """)

    # Email Drafts Table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS email_drafts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        company TEXT,
        website TEXT,
        target_email TEXT,
        subject TEXT,
        body TEXT,
        image_url TEXT
    )
    """)

    # Email Suppressions Table — unsubscribed / bounced / complained addresses.
    # Checked before every send (SESSender.send_email/send_followup) so we
    # never re-email someone who opted out, which is both a deliverability
    # risk (spam complaints tank sender reputation) and a compliance one
    # (CAN-SPAM/List-Unsubscribe-Post requires honoring opt-outs).
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS email_suppressions (
        email TEXT PRIMARY KEY,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        reason TEXT
    )
    """)

    # ONE-TIME CLEANUP: Remove historical Google Maps API costs since it is now free.
    # Guarded by PRAGMA user_version so this DELETE runs once ever, not on every
    # init_db() call (init_db() is called from every public function in this module).
    cursor.execute("PRAGMA user_version")
    schema_version = cursor.fetchone()[0]
    if schema_version < 1:
        cursor.execute("DELETE FROM cost_logs WHERE category = 'Google Maps API'")
        cursor.execute("PRAGMA user_version = 1")

    # Add message_id to email_history for follow-up threading (In-Reply-To/
    # References headers) — added after the table already existed in the wild,
    # so it's a migration, not part of the CREATE TABLE above.
    if schema_version < 2:
        cursor.execute("ALTER TABLE email_history ADD COLUMN message_id TEXT")
        cursor.execute("PRAGMA user_version = 2")

    # Email Opens Table — one row per tracking-pixel fetch, not per email.
    # A single message can be fetched many times (reopened, forwarded,
    # re-rendered), and the raw hits are worth keeping: collapsing to a
    # boolean at write time would throw away the repeat-open signal, which is
    # the more interesting one. Aggregation happens at read time instead.
    # No FK to email_history: the pixel is matched by a digest of the
    # Message-ID (see emailer/tracking.py), and a hit can legitimately arrive
    # for a message that was sent outside this database.
    if schema_version < 3:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS email_opens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tracking_id TEXT NOT NULL,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            user_agent TEXT,
            ip_hash TEXT,
            is_automated INTEGER DEFAULT 0
        )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_opens_tracking ON email_opens (tracking_id)")
        cursor.execute("PRAGMA user_version = 3")

    # Email Replies Table — inbound mail matched back to something we sent.
    # reply_message_id is the PRIMARY KEY so re-scanning the same mailbox is
    # idempotent: the checker re-reads a rolling window of days and will see
    # the same reply many times, and INSERT OR REPLACE turns that into a
    # no-op rather than a pile of duplicates inflating the one metric here
    # that's meant to be trustworthy.
    if schema_version < 4:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS email_replies (
            reply_message_id TEXT PRIMARY KEY,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            in_reply_to TEXT,
            from_email TEXT,
            target_email TEXT,
            subject TEXT,
            is_auto INTEGER DEFAULT 0,
            is_bounce INTEGER DEFAULT 0
        )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_replies_thread ON email_replies (in_reply_to)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_replies_target ON email_replies (target_email)")
        cursor.execute("PRAGMA user_version = 4")

    # review_warnings on email_drafts — the AI-audit accuracy checks
    # (_check_number_hallucination, _verify_grounding, etc. in
    # analyzer/ai_audit.py) used to only print() their findings, which
    # meant real signal ("this cites a number that isn't in the source
    # data") only ever reached a Railway log line nobody was watching while
    # actually reviewing a draft. Stored as a JSON-encoded list of warning
    # strings (possibly empty); parsed back to a list in get_drafts().
    if schema_version < 5:
        cursor.execute("ALTER TABLE email_drafts ADD COLUMN review_warnings TEXT")
        cursor.execute("PRAGMA user_version = 5")

    # Copy characteristics recorded at send time, so an outcome (an open, a
    # reply) can be traced back to a choice about the email. Without these
    # every send is structurally identical and indistinguishable after the
    # fact, which means copy can only ever be tuned by guesswork — the
    # engagement tables already collect real outcome data that nothing could
    # be correlated against.
    if schema_version < 6:
        cursor.execute("ALTER TABLE email_history ADD COLUMN variant TEXT")
        cursor.execute("ALTER TABLE email_history ADD COLUMN body_word_count INTEGER")
        cursor.execute("PRAGMA user_version = 6")

    # Cache for analyzer/mca_lookup.py's data.gov.in Company Master Data
    # queries, keyed on the SAME normalised name used for matching (see
    # mca_lookup._normalise_company_name) so a cache hit and a real lookup
    # agree on what counts as "the same company". company_data is NULL for a
    # cached miss (checked, confidently found nothing) — distinct from no row
    # at all (never checked) — so a genuine absence doesn't get re-queried
    # against the free tier's daily rate limit on every re-audit.
    if schema_version < 7:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mca_lookup_cache (
                normalised_name TEXT PRIMARY KEY,
                company_data TEXT,
                looked_up_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("PRAGMA user_version = 7")

    # VADER sentiment of a genuine reply's body ("positive"/"negative"/
    # "neutral", or "" when body parsing/scoring failed) — see
    # emailer/reply_checker.py. A reply used to only mean "stop following
    # up"; this is what lets "replied — sounds interested" be told apart
    # from "replied — declined" without a human re-reading every inbox
    # thread by hand.
    if schema_version < 8:
        cursor.execute("ALTER TABLE email_replies ADD COLUMN sentiment TEXT DEFAULT ''")
        cursor.execute("PRAGMA user_version = 8")

    # Social Media page (2026-09-10) — outreach drafts for a business's
    # social presence, kept separate from email_drafts (website audits). One
    # row per channel: an operator can save an email, a DM and a WhatsApp
    # draft for the same profile. issues_json is the SocialIssue list the
    # copy was grounded in, kept so the card can show what the message is about.
    if schema_version < 9:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS social_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
                company TEXT,
                platform TEXT,
                handle TEXT,
                profile_url TEXT,
                channel TEXT,
                target TEXT,
                subject TEXT,
                body TEXT,
                issues_json TEXT
            )
        """)
        cursor.execute("PRAGMA user_version = 9")

    # Links a follow-up send back to the original email_history row it
    # replied to (2026-09-15). Before this, a follow-up logged via
    # /api/send-followup was just another row with variant="followup-ai" —
    # indistinguishable from a fresh send once you were looking at the list
    # later, and there was no way to tell "has this lead already been
    # followed up on" without re-reading every row's body. NULL means either
    # an original send, or a follow-up logged before this column existed.
    if schema_version < 10:
        cursor.execute("ALTER TABLE email_history ADD COLUMN followup_of INTEGER")
        cursor.execute("PRAGMA user_version = 10")

    # Lets the History tab filter/count sends by what was searched for
    # (2026-09-21, "how many mails to agriculture how many to textile").
    # Neither the niche nor the sector bucket was ever persisted before —
    # AuditRequest.sector/sector_detail only fed the draft-generation
    # prompt, never the send call, so email_history had no way to answer
    # "how many of these went to X" at all. `sector` is the coarse bucket
    # (agriculture/textile/blank — matches AuditRequest.sector exactly);
    # `niche` is the raw term actually searched (e.g. "Dentist", "Organic
    # Farming Supplies"), captured for every search now, not just
    # agriculture/textile matches. Both NULL on any row sent before this —
    # there is no way to retroactively know what a past send was for.
    if schema_version < 11:
        cursor.execute("ALTER TABLE email_history ADD COLUMN sector TEXT")
        cursor.execute("ALTER TABLE email_history ADD COLUMN niche TEXT")
        cursor.execute("PRAGMA user_version = 11")

    # Same sector/niche columns on email_drafts, one version later — this is
    # the actual capture point. AuditRequest.sector/sector_detail are only
    # ever known at draft-generation time; /api/send only receives
    # subject/body/company/website from the frontend, so the single robust
    # way to get sector/niche onto the eventual email_history row is to
    # stash them on the draft here and have /api/send copy them across when
    # it looks the draft up anyway (for the review_warnings gate) — no
    # frontend send call site needs to change.
    if schema_version < 12:
        cursor.execute("ALTER TABLE email_drafts ADD COLUMN sector TEXT")
        cursor.execute("ALTER TABLE email_drafts ADD COLUMN niche TEXT")
        cursor.execute("PRAGMA user_version = 12")

    # Whether the draft was generated with the automation pitch line
    # (BaseSender._AUTOMATION_PITCH_LINE, added 2026-09-27). Captured for
    # exactly one reason: so get_variant_performance() can answer whether
    # that line earns the words it costs, instead of it being argued about
    # the way all this copy was before `variant` existed at all.
    #
    # Stored on the draft for the same reason sector/niche are (v12 above):
    # the flag is only ever known at draft-generation time, and /api/send
    # receives only subject/body/company/website from the frontend. The send
    # path already looks the draft up for the review_warnings gate, so it
    # can read this across at no extra cost and no frontend send call site
    # has to change.
    #
    # INTEGER not BOOLEAN because SQLite has no boolean type; DEFAULT 0 so
    # every draft written before this column existed reads as "no pitch",
    # which is true — the line did not exist yet.
    if schema_version < 13:
        cursor.execute("ALTER TABLE email_drafts ADD COLUMN include_automation_pitch INTEGER DEFAULT 0")
        cursor.execute("PRAGMA user_version = 13")

    # Schema v14 (2026-10-15): CSV import outreach queue. A batch is one
    # uploaded file; a lead is one row after validation, carrying its status
    # through ready -> drafted -> approved -> sent. person_phone,
    # person_linkedin_url and employees are deliberately not stored (data
    # minimisation: nothing in this feature uses them). See
    # docs/superpowers/specs/2026-10-15-csv-import-outreach-design.md.
    if schema_version < 14:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS import_batches (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
            filename      TEXT,
            total_rows    INTEGER NOT NULL,
            ready_count   INTEGER NOT NULL,
            skipped_count INTEGER NOT NULL
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS import_leads (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id         INTEGER NOT NULL,
            person_name      TEXT,
            person_title     TEXT,
            person_seniority TEXT,
            email            TEXT NOT NULL,
            organization     TEXT,
            domain           TEXT,
            industry         TEXT,
            city             TEXT,
            state            TEXT,
            country          TEXT,
            status           TEXT NOT NULL,
            skip_reason      TEXT,
            subject          TEXT,
            body             TEXT,
            review_warnings  TEXT,
            source_quote     TEXT,
            drafted_at       DATETIME,
            sent_at          DATETIME,
            history_id       INTEGER,
            error            TEXT,
            FOREIGN KEY (batch_id) REFERENCES import_batches(id)
        )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_import_leads_batch_status ON import_leads(batch_id, status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_import_leads_email ON import_leads(email)")
        cursor.execute("PRAGMA user_version = 14")

    # Schema v15 (2026-10-21): designed-flaw email fields on import leads.
    # audit_status defaults to 'none' and SQLite fills existing rows with that
    # default on ADD COLUMN, so a filter on 'none' matches every pre-v15 lead.
    # flaw_shots and design_json hold JSON (list and object respectively).
    if schema_version < 15:
        for column in (
            "audit_status TEXT DEFAULT 'none'", "audit_error TEXT", "audited_at DATETIME",
            "flaw_shots TEXT", "html_body TEXT", "design_json TEXT",
        ):
            cursor.execute(f"ALTER TABLE import_leads ADD COLUMN {column}")
        cursor.execute("PRAGMA user_version = 15")

    # Schema v16 (2026-10-23): measured findings that have no boxed screenshot
    # (JSON list of {"key", "description"}), kept so a text draft can cite them.
    if schema_version < 16:
        cursor.execute("ALTER TABLE import_leads ADD COLUMN text_findings TEXT")
        cursor.execute("PRAGMA user_version = 16")

    # Schema v17 (2026-11-02): other addresses from the lead's contact page that
    # ride in the same email's To line (JSON list; NULL = none). Stored on the
    # draft (what will be sent) and on the history row (what was sent).
    if schema_version < 17:
        # Skip a column that is already there, so a migration that was
        # interrupted half way (or re-run on a database restored from backup)
        # finishes instead of failing on "duplicate column name".
        for table in ("email_drafts", "email_history"):
            existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            if "extra_emails" not in existing:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN extra_emails TEXT")
        cursor.execute("PRAGMA user_version = 17")

    # Schema v18 (2026-11-17): app-wide key/value settings. First key is
    # `sending_paused` (emailer/send_guard.py); a MISSING row means paused, so a
    # fresh database never starts sending on its own. A backup keeps the row it
    # had ("0" if sending was on), so scripts/backup_data.py writes every
    # snapshot with sending_paused = "1"; a copy made any other way must be
    # paused by hand before the app starts on it (CLAUDE.md 5.16).
    if schema_version < 18:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """)
        cursor.execute("PRAGMA user_version = 18")

    # Schema v19 (2026-11-17): the outreach lead store (outreach/store.py). An
    # outreach lead carries industry, geography, the 1 to 5 score and its own
    # two touch sequence state; a batch is one same geography send run.
    # import_leads gains archive columns: off target leads are archived, never
    # deleted (owner rule D3), and archived rows leave default lists and sends.
    if schema_version < 19:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS outreach_leads (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at         DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at         DATETIME DEFAULT CURRENT_TIMESTAMP,
            company            TEXT,
            contact_name       TEXT,
            contact_role       TEXT,
            email              TEXT,
            website            TEXT,
            instagram_handle   TEXT,
            industry           TEXT,
            geography          TEXT NOT NULL DEFAULT 'other',
            revenue_band       TEXT NOT NULL DEFAULT 'unknown',
            sells_d2c          INTEGER NOT NULL DEFAULT 0,
            brand_visible      INTEGER NOT NULL DEFAULT 0,
            source             TEXT,
            source_ref         TEXT,
            auto_snapshot_json TEXT,
            score              INTEGER NOT NULL DEFAULT 0,
            score_json         TEXT,
            status             TEXT NOT NULL DEFAULT 'needs_research',
            archived_reason    TEXT,
            archived_at        DATETIME,
            last_error         TEXT,
            subject_1          TEXT,
            body_1             TEXT,
            variant_1          TEXT,
            pdf_path           TEXT,
            pdf_sha256         TEXT,
            queued_at          DATETIME,
            batch_id           INTEGER,
            touch1_sent_at     DATETIME,
            touch1_message_id  TEXT,
            touch1_history_id  INTEGER,
            touch2_due_at      DATETIME,
            touch2_sent_at     DATETIME,
            touch2_history_id  INTEGER,
            replied_at         DATETIME,
            inactive_reason    TEXT
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS outreach_batches (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
            geography     TEXT NOT NULL,
            lead_ids_json TEXT NOT NULL DEFAULT '[]',
            status        TEXT NOT NULL DEFAULT 'pending',
            sent_count    INTEGER NOT NULL DEFAULT 0,
            failed_count  INTEGER NOT NULL DEFAULT 0,
            error         TEXT
        )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_leads_status ON outreach_leads(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_leads_email ON outreach_leads(email)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_leads_handle ON outreach_leads(instagram_handle)")
        # Same skip-if-present rule as v17, so an interrupted run finishes.
        existing = {row[1] for row in cursor.execute("PRAGMA table_info(import_leads)")}
        for name, kind in (("archived_reason", "TEXT"), ("archived_at", "DATETIME")):
            if name not in existing:
                cursor.execute(f"ALTER TABLE import_leads ADD COLUMN {name} {kind}")
        cursor.execute("PRAGMA user_version = 19")

    # Schema v20 (2026-11-17): outreach audits (outreach/audits.py). One row per
    # lead per source: `manual` is the hand made audit (D5) that the day 1 email
    # and the client PDF are built from; `auto` is the automatic first filter.
    # An edit overwrites the manual row. JSON columns hold the findings, the
    # numbers the auditor recorded and the stored screenshot list.
    if schema_version < 20:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS outreach_audits (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id           INTEGER NOT NULL,
            source            TEXT NOT NULL,
            auditor           TEXT,
            audited_on        TEXT,
            brand_observation TEXT,
            findings_json     TEXT NOT NULL DEFAULT '[]',
            numbers_json      TEXT NOT NULL DEFAULT '{}',
            screenshots_json  TEXT NOT NULL DEFAULT '[]',
            stat_choice       TEXT NOT NULL DEFAULT '',
            created_at        DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at        DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(lead_id, source)
        )
        """)
        cursor.execute("PRAGMA user_version = 20")

    # Schema v21 (2026-11-17): email_history.delivery_status. NULL or "" is a
    # normal accepted send; "unknown" is a send whose SMTP connection failed
    # during or after the message data (emailer/smtp_sender.DeliveryUnknownError):
    # it may have been delivered, so it is logged (the caps and reply matching
    # see it) and never retried. Same skip-if-present rule as v17.
    if schema_version < 21:
        existing = {row[1] for row in cursor.execute("PRAGMA table_info(email_history)")}
        if "delivery_status" not in existing:
            cursor.execute("ALTER TABLE email_history ADD COLUMN delivery_status TEXT")
        cursor.execute("PRAGMA user_version = 21")

    # Schema v22 (2026-11-18): the day 1 sender's safety columns.
    # outreach_batches.heartbeat_at: the running batch's lease, refreshed by
    # the process sending it, so another process never takes over or settles
    # a live batch (outreach/runner.py). outreach_leads.reached_transport: 1
    # once a send was handed to the transport and it is not known for sure
    # that nothing was delivered; retrying such a lead needs the owner's
    # confirmation. Same skip-if-present rule as v17.
    if schema_version < 22:
        for table, name, kind in (("outreach_batches", "heartbeat_at", "TEXT"),
                                  ("outreach_leads", "reached_transport", "INTEGER NOT NULL DEFAULT 0")):
            existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            if name not in existing:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        cursor.execute("PRAGMA user_version = 22")

    # Schema v23 (2026-11-18): backfill outreach_leads.reached_transport for
    # failures recorded before v22 existed (they all read 0). A failed lead
    # whose error is not one of the known "certainly not delivered" errors
    # (emailer/smtp_sender.NotDeliveredError's messages) may have reached the
    # mail server, so retrying it needs the owner's confirmation again. Data
    # only; rerunning it is harmless.
    if schema_version < 23:
        rows = cursor.execute(
            "SELECT id, last_error FROM outreach_leads WHERE status = 'failed' AND COALESCE(reached_transport, 0) = 0"
        ).fetchall()
        for lead_id, last_error in rows:
            if not known_not_delivered(last_error):
                cursor.execute("UPDATE outreach_leads SET reached_transport = 1 WHERE id = ?", (lead_id,))
        cursor.execute("PRAGMA user_version = 23")

    # Schema v24 (2026-11-18): the day 4 follow-up copy (outreach/sequence.py).
    # outreach_leads.subject_2 / body_2 hold the day 4 subject and body
    # rendered and copy checked at queue time, next to the PDF built then; the
    # follow-up sends exactly this copy (checked again at send time), never a
    # re-render from an audit that may have aged. Same skip-if-present rule as v17.
    if schema_version < 24:
        existing = {row[1] for row in cursor.execute("PRAGMA table_info(outreach_leads)")}
        for name in ("subject_2", "body_2"):
            if name not in existing:
                cursor.execute(f"ALTER TABLE outreach_leads ADD COLUMN {name} TEXT")
        cursor.execute("PRAGMA user_version = 24")

    # Schema v25 (2026-11-18): the Replies inbox (outreach Task 10). The reply
    # checker now stores the sender's display name, a 280 character de-quoted
    # snippet of the reply text, the mailbox label and the outreach lead it
    # matched; the owner's tag and the seen time are set from the inbox and a
    # rescan never touches them (log_reply). Replies recorded before the inbox
    # existed were already visible in History, so they start out seen (only
    # when seen_at is being added, so a rerun never marks new replies seen).
    # Same skip-if-present rule as v17.
    if schema_version < 25:
        existing = {row[1] for row in cursor.execute("PRAGMA table_info(email_replies)")}
        adding_seen = "seen_at" not in existing
        for name, kind in (("from_name", "TEXT"), ("snippet", "TEXT"), ("tag", "TEXT DEFAULT ''"),
                           ("tagged_at", "DATETIME"), ("seen_at", "DATETIME"),
                           ("outreach_lead_id", "INTEGER"), ("mailbox", "TEXT")):
            if name not in existing:
                cursor.execute(f"ALTER TABLE email_replies ADD COLUMN {name} {kind}")
        if adding_seen:
            cursor.execute("UPDATE email_replies SET seen_at = COALESCE(timestamp, CURRENT_TIMESTAMP)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_replies_lead ON email_replies (outreach_lead_id)")
        cursor.execute("PRAGMA user_version = 25")

    # Schema v26 (2026-11-19): email_history.open_tracked. 1 when the send
    # really carried the open tracking pixel (emailer/tracking.was_embedded at
    # log time), 0 when it did not, NULL for sends logged before this existed
    # (unknown, so never counted as tracked). The weekly analytics compute an
    # open rate only over tracked sends. Same skip-if-present rule as v17.
    if schema_version < 26:
        existing = {row[1] for row in cursor.execute("PRAGMA table_info(email_history)")}
        if "open_tracked" not in existing:
            cursor.execute("ALTER TABLE email_history ADD COLUMN open_tracked INTEGER")
        cursor.execute("PRAGMA user_version = 26")

    # Schema v27 (2026-11-23): the contact search and company size check of the
    # hand audit (outreach/audits.py). outreach_audits.contact_json holds the
    # person the run found to email (name, role, email, source link), and
    # company_size_json its size estimate (band, evidence, source link).
    # outreach_leads.allow_no_name is the owner's per lead tick that lets a lead
    # be queued without a named contact (the greeting is then "Hi there,").
    # Same skip-if-present rule as v17.
    if schema_version < 27:
        for table, name, decl in (("outreach_audits", "contact_json", "TEXT NOT NULL DEFAULT '{}'"),
                                  ("outreach_audits", "company_size_json", "TEXT NOT NULL DEFAULT '{}'"),
                                  ("outreach_leads", "allow_no_name", "INTEGER NOT NULL DEFAULT 0")):
            existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            if name not in existing:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        cursor.execute("PRAGMA user_version = 27")

    # Schema v28 (2026-11-23): outreach_leads.allow_override is the owner's per lead
    # "send anyway" tick: it lets a lead through the industry, score and company
    # size rules (never the safety rules: suppression, duplicates, already emailed).
    if schema_version < 28:
        existing = {row[1] for row in cursor.execute("PRAGMA table_info(outreach_leads)")}
        if "allow_override" not in existing:
            cursor.execute("ALTER TABLE outreach_leads ADD COLUMN allow_override INTEGER NOT NULL DEFAULT 0")
        cursor.execute("PRAGMA user_version = 28")

    conn.commit()
    conn.close()


# Message fragments of emailer/smtp_sender.NotDeliveredError (and its
# RecipientRefusedError): failures that certainly delivered nothing. Used only
# to backfill reached_transport on old failures (schema v23). "SMTP error
# 5xx" is deliberately not here: the same text is used for a failure after
# the message data, which may have delivered.
KNOWN_NOT_DELIVERED_MARKERS = (
    "SMTP transport is not configured",
    "rejected the login for",
    "does not support STARTTLS",
    "TLS with ",
    "refused the sender address",
    "refused the recipient",
)


def known_not_delivered(last_error) -> bool:
    text = str(last_error or "")
    return any(marker in text for marker in KNOWN_NOT_DELIVERED_MARKERS)


def get_setting(key: str, default: str | None = None) -> str | None:
    """Value of an app_settings row, or `default` when the row is missing."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    """Insert or replace an app_settings row (updated_at refreshed)."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()

def log_cost(category: str, cost: float, description: str = ""):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO cost_logs (category, cost, description) VALUES (?, ?, ?)",
        (category, cost, description)
    )
    conn.commit()
    conn.close()

def log_email(company: str, website: str, target_email: str, sender_email: str, subject: str, body: str, message_id: str = "", variant: str = "", followup_of: int | None = None, sector: str = "", niche: str = "", extra_emails: list[str] | None = None, delivery_status: str = "", open_tracked: bool | None = None) -> int:
    """
    Record a real send and return the new row's id. `extra_emails` are the
    other To recipients of the same message (None/empty = a single recipient).
    `delivery_status` "unknown" flags a send that may or may not have been
    delivered (schema v21); it still counts toward the caps. `open_tracked`
    (schema v26) records whether the message carried the tracking pixel; by
    default it is read from emailer/tracking.was_embedded(message_id).

    `variant` exists so engagement can later be attributed to a copy decision
    rather than to nothing — see get_variant_performance(). The word count is
    derived here rather than passed in, so it can never disagree with the
    body actually stored. `followup_of` is the email_history id of the
    original send this one follows up on — set only by /api/send-followup;
    a first-touch send leaves it NULL. It's what lets the History tab tell
    "already followed up" apart from "still waiting" without re-reading
    every row's body. `sector`/`niche` are what the lead was searched under
    (see AuditRequest.sector's docstring) — empty for sources with no niche
    concept (nearby search, Krishi Maharashtra's fixed dataset, an MNC
    lookup by name) and for anything sent before this existed.
    """
    if open_tracked is None:
        try:
            from emailer.tracking import was_embedded
            open_tracked = was_embedded(message_id)
        except Exception:
            open_tracked = False
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO email_history (company, website, target_email, sender_email, subject, body, message_id, variant, body_word_count, followup_of, sector, niche, extra_emails, delivery_status, open_tracked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (company, website, target_email, sender_email, subject, body, message_id,
         variant or None, len((body or "").split()), followup_of, sector or None, niche or None,
         json.dumps(extra_emails) if extra_emails else None, delivery_status or None,
         1 if open_tracked else 0)
    )
    row_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return row_id

def count_emails_sent_today() -> int:
    """
    Number of emails actually sent in the last 24h, read from the real send
    log rather than an in-process counter.

    DAILY_EMAIL_LIMIT used to be enforced only in main.py's batch loop,
    which never sends (it drafts to Sheets — see main.py:process_single_lead,
    whose "emailed" branch is unreachable), so the cap didn't constrain the
    path emails actually go out on: the Drafts inbox -> /api/send. On a
    brand-new sending domain the daily volume ceiling is the whole point of
    the warm-up, so it has to be enforced where sending really happens, and
    it has to survive restarts — hence counting rows, not a module global.

    CURRENT_TIMESTAMP is UTC, so this is a rolling 24h window rather than a
    calendar day; close enough for a volume guard and immune to timezone
    edge cases.
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM email_history WHERE timestamp >= datetime('now', '-1 day')")
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else 0


def count_emails_sent_since(utc_iso: str) -> int:
    """Rows in the send log at or after `utc_iso` ("YYYY-MM-DD HH:MM:SS", UTC,
    the same format CURRENT_TIMESTAMP writes). Every send path logs a row, so
    this counts first touches, follow-ups and social emails alike."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM email_history WHERE timestamp >= ?", (utc_iso,)
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else 0


# Any character outside printable ASCII (space to tilde).
_NON_ASCII_GLOB = "*[^ -~]*"


# email_history.delivery_status values set by the owner's resolve-delivery
# action on a send that was "unknown" (outreach/runner.resolve_delivery).
DELIVERY_CONFIRMED_SENT = "confirmed_sent"
DELIVERY_CONFIRMED_NOT_SENT = "confirmed_not_sent"


def set_history_delivery_status(history_id: int, status: str) -> bool:
    """Record the owner's verdict on one send row. True when a row changed."""
    if status not in (DELIVERY_CONFIRMED_SENT, DELIVERY_CONFIRMED_NOT_SENT):
        raise ValueError(f"Unknown delivery status: {status!r}")
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        changed = conn.execute("UPDATE email_history SET delivery_status = ? WHERE id = ?",
                               (status, int(history_id))).rowcount > 0
        conn.commit()
        return changed
    finally:
        conn.close()


def latest_history_row(email: str, variant_prefix: str) -> dict | None:
    """The newest email_history row to this address (main recipient,
    lowercased and trimmed) whose variant starts with variant_prefix."""
    address = (email or "").strip().lower()
    if not address:
        return None
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM email_history WHERE lower(trim(COALESCE(target_email, ''))) = ? "
            "AND COALESCE(variant, '') LIKE ? ORDER BY id DESC LIMIT 1",
            (address, variant_prefix.replace("%", "") + "%"),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def has_been_emailed(email: str, *, exclude_history_ids=()) -> bool:
    """True when email_history holds any send (any variant, including a
    "delivery unknown" one) to this address, as the main recipient or as a
    co-recipient on the To line (extra_emails, the same message per
    get_co_recipients). Compared lowercased and trimmed, like
    import_store.load_blockers. A row the owner confirmed was never sent
    (delivery_status confirmed_not_sent) does not count.

    exclude_history_ids: rows to ignore, explicitly. A later gate on the same
    lead (its day 4 touch) passes the lead's own day 1 row here; nothing else
    should."""
    address = (email or "").strip().lower()
    if not address:
        return False
    excluded = sorted({int(i) for i in (exclude_history_ids or ()) if i is not None})
    not_in = f" AND id NOT IN ({', '.join('?' * len(excluded))})" if excluded else ""
    # A send the owner checked and confirmed never left (resolve-delivery,
    # "not_sent") is not an email to this address; the caps still count it.
    not_in += f" AND COALESCE(delivery_status, '') != '{DELIVERY_CONFIRMED_NOT_SENT}'"
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        # SQL narrows the table to candidate rows: the address as a substring
        # of either column (ASCII case folded by lower()), plus every row
        # holding a non ASCII character or a JSON backslash-u escape, which SQLite's
        # ASCII only lower() cannot fold. The exact comparison is in Python.
        rows = conn.execute(
            "SELECT target_email, extra_emails FROM email_history WHERE ("
            "instr(lower(COALESCE(target_email, '')), ?) > 0 "
            "OR instr(lower(COALESCE(extra_emails, '')), ?) > 0 "
            "OR COALESCE(target_email, '') GLOB ? OR COALESCE(extra_emails, '') GLOB ? "
            "OR instr(COALESCE(extra_emails, ''), '\\u') > 0)" + not_in,
            [address, address, _NON_ASCII_GLOB, _NON_ASCII_GLOB, *excluded],
        ).fetchall()
    finally:
        conn.close()
    for target, extras in rows:
        if (target or "").strip().lower() == address:
            return True
        if extras and address in {a.strip().lower() for a in _decode_email_list(extras)}:
            return True
    return False


def has_genuine_reply_from(email: str) -> bool:
    """True when `email` has sent a real reply (not an auto reply, not a
    bounce), matched either as the reply's sender or as the address we mailed."""
    address = (email or "").strip().lower()
    if not address:
        return False
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT 1 FROM email_replies WHERE (lower(trim(target_email)) = ? OR lower(trim(from_email)) = ?) "
            "AND COALESCE(is_auto, 0) = 0 AND COALESCE(is_bounce, 0) = 0 LIMIT 1",
            (address, address),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


# Outreach lead statuses that mean a touch has happened or may have happened
# (send_guard.check_legacy_route). Other statuses count only with a day 1 on
# record (touch1_sent_at / touch1_history_id) or a send that reached the
# transport (reached_transport).
OUTREACH_TOUCHED_STATUSES = ("sending_1", "sent_1", "sending_2", "inactive", "check_delivery")


def outreach_touched_lead_ids(email: str) -> list[int]:
    """Ids of outreach leads (archived ones too) with this address that have
    had a touch: a status in OUTREACH_TOUCHED_STATUSES, or a day 1 on record,
    or a send that reached the transport. [] for an unknown address."""
    address = (email or "").strip().lower()
    if not address:
        return []
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT id, email FROM outreach_leads WHERE (email = ? OR lower(trim(email)) = ?) AND ("
            f"status IN ({', '.join('?' * len(OUTREACH_TOUCHED_STATUSES))}) "
            "OR touch1_sent_at IS NOT NULL OR touch1_history_id IS NOT NULL "
            "OR COALESCE(reached_transport, 0) = 1) ORDER BY id",
            (address, address, *OUTREACH_TOUCHED_STATUSES),
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows if (r[1] or "").strip().lower() == address]


def has_bounce_for(email: str) -> bool:
    """True when a bounce notification was matched to a send to `email`
    (email_replies.target_email is the address of the matched send). A
    delayed delivery notice (logged with sentiment "delayed" by the reply
    checker) is not a bounce."""
    address = (email or "").strip().lower()
    if not address:
        return False
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT 1 FROM email_replies WHERE lower(trim(target_email)) = ? AND COALESCE(is_bounce, 0) = 1 "
            "AND COALESCE(sentiment, '') != 'delayed' LIMIT 1",
            (address,),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def add_suppression(email: str, reason: str = "unsubscribe"):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO email_suppressions (email, reason) VALUES (?, ?)",
        (email.strip().lower(), reason)
    )
    conn.commit()
    conn.close()

def is_suppressed(email: str) -> bool:
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM email_suppressions WHERE email = ?", (email.strip().lower(),))
    row = cursor.fetchone()
    conn.close()
    return row is not None

def get_costs():
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM cost_logs ORDER BY timestamp DESC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def log_email_open(tracking_id: str, user_agent: str = "", ip_hash: str = "", is_automated: bool = False):
    """Record one tracking-pixel fetch. See emailer/tracking.py on what this does and doesn't mean."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO email_opens (tracking_id, user_agent, ip_hash, is_automated) VALUES (?, ?, ?, ?)",
        (tracking_id, user_agent[:300], ip_hash, 1 if is_automated else 0)
    )
    conn.commit()
    conn.close()


def get_open_summary() -> dict:
    """
    Per-message open aggregates, keyed by tracking_id.

    Automated fetches are counted separately rather than dropped — a message
    whose only hits came from a scanner genuinely hasn't been read, and that
    reads very differently from one with no hits at all.
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("""
        SELECT tracking_id,
               SUM(CASE WHEN is_automated = 0 THEN 1 ELSE 0 END) AS open_count,
               SUM(CASE WHEN is_automated = 1 THEN 1 ELSE 0 END) AS automated_count,
               MIN(CASE WHEN is_automated = 0 THEN timestamp END) AS first_opened_at,
               MAX(CASE WHEN is_automated = 0 THEN timestamp END) AS last_opened_at
        FROM email_opens
        GROUP BY tracking_id
    """)
    rows = cursor.fetchall()
    conn.close()
    return {row["tracking_id"]: dict(row) for row in rows}


def log_reply(reply_message_id: str, in_reply_to: str, from_email: str, target_email: str,
              subject: str = "", is_auto: bool = False, is_bounce: bool = False, sentiment: str = "",
              from_name: str = "", snippet: str = "", mailbox: str = "",
              outreach_lead_id: int | None = None):
    """
    Record one inbound message matched to something we sent.

    An upsert keyed on the reply's own Message-ID, because the checker
    re-scans a rolling window and will see the same reply on every run. A
    rescan updates only the scan fields: the owner's tag, tagged_at and
    seen_at (the Replies inbox) and the first recorded timestamp are never
    touched, and an empty sentiment, snippet, name, mailbox or lead id (a body
    fetch that failed this time) keeps the value an earlier scan stored. A
    reply that carries no Message-ID at all gets a synthetic key derived from
    its own content, so those stay idempotent too instead of all colliding on
    the empty string.
    """
    init_db()
    key = (reply_message_id or "").strip()
    if not key:
        import hashlib
        seed = f"{from_email}|{subject}|{in_reply_to}".encode("utf-8")
        key = f"<synthetic-{hashlib.blake2s(seed, digest_size=12).hexdigest()}>"

    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            """INSERT INTO email_replies
               (reply_message_id, in_reply_to, from_email, target_email, subject, is_auto, is_bounce, sentiment,
                from_name, snippet, mailbox, outreach_lead_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(reply_message_id) DO UPDATE SET
                 in_reply_to = excluded.in_reply_to,
                 from_email = excluded.from_email,
                 target_email = excluded.target_email,
                 subject = excluded.subject,
                 is_auto = excluded.is_auto,
                 is_bounce = excluded.is_bounce,
                 sentiment = COALESCE(NULLIF(excluded.sentiment, ''), email_replies.sentiment),
                 from_name = COALESCE(NULLIF(excluded.from_name, ''), email_replies.from_name),
                 snippet = COALESCE(NULLIF(excluded.snippet, ''), email_replies.snippet),
                 mailbox = COALESCE(NULLIF(excluded.mailbox, ''), email_replies.mailbox),
                 outreach_lead_id = COALESCE(excluded.outreach_lead_id, email_replies.outreach_lead_id)""",
            (key, in_reply_to, (from_email or "").strip().lower(), (target_email or "").strip().lower(),
             (subject or "")[:300], 1 if is_auto else 0, 1 if is_bounce else 0, sentiment or "",
             (from_name or "")[:200], (snippet or "")[:REPLY_SNIPPET_CHARS], mailbox or "",
             int(outreach_lead_id) if outreach_lead_id is not None else None),
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- Replies inbox (schema v25)

REPLY_SNIPPET_CHARS = 280
# Owner tags on a genuine reply, in display order. "" means untagged.
REPLY_TAGS = ("hot", "follow_up", "not_now", "unsubscribe", "meeting_booked")
REPLY_TAG_LABELS = {"hot": "Hot", "follow_up": "Follow-up", "not_now": "Not Now",
                    "unsubscribe": "Unsubscribe", "meeting_booked": "Meeting booked"}
# Tags that count as a positive reply in the weekly analytics.
POSITIVE_REPLY_TAGS = ("hot", "follow_up", "meeting_booked")
REPLY_FILTERS = ("all", "unread", "untagged", *REPLY_TAGS)
_GENUINE = "COALESCE(is_auto, 0) = 0 AND COALESCE(is_bounce, 0) = 0"


def _now_utc_sql() -> str:
    from datetime import timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _in(values) -> str:
    return ", ".join("?" * len(values))


def _inbox_rows(where: str = "", params=(), *, limit: int | None = None, offset: int = 0) -> list[dict]:
    """Genuine replies (no auto replies, no bounces), newest first, each with
    the company and outreach lead it belongs to: the matched outreach lead's
    company first, else the company of the History row it answered (by
    Message-ID, else the newest send to the address it matched). Only the
    History rows of the page's own replies are read."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        page = ""
        page_params = list(params)
        if limit is not None:
            page = " LIMIT ? OFFSET ?"
            page_params += [int(limit), max(0, int(offset))]
        replies = [dict(r) for r in conn.execute(
            f"SELECT * FROM email_replies WHERE {_GENUINE}{' AND ' + where if where else ''} "
            f"ORDER BY timestamp DESC, reply_message_id DESC{page}", page_params)]
        lead_ids = sorted({r["outreach_lead_id"] for r in replies if r.get("outreach_lead_id") is not None})
        leads = {}
        if lead_ids:
            leads = {row["id"]: dict(row) for row in conn.execute(
                f"SELECT id, company, status, email FROM outreach_leads WHERE id IN ({_in(lead_ids)})", lead_ids)}
        msgids = sorted({r["in_reply_to"] for r in replies if r.get("in_reply_to")})
        addresses = sorted({(r.get("target_email") or "").strip().lower() for r in replies} - {""})
        by_msgid, by_address = {}, {}
        if msgids:
            for row in conn.execute(
                    f"SELECT company, message_id FROM email_history WHERE message_id IN ({_in(msgids)}) "
                    "ORDER BY timestamp DESC, id DESC", msgids):
                by_msgid.setdefault(row["message_id"], row["company"])
        if addresses:
            for row in conn.execute(
                    "SELECT company, lower(trim(target_email)) AS target FROM email_history "
                    f"WHERE lower(trim(target_email)) IN ({_in(addresses)}) ORDER BY timestamp DESC, id DESC",
                    addresses):
                by_address.setdefault(row["target"], row["company"])
    finally:
        conn.close()

    rows = []
    for r in replies:
        lead = leads.get(r.get("outreach_lead_id"))
        company = (lead or {}).get("company") or by_msgid.get(r.get("in_reply_to") or "") \
            or by_address.get((r.get("target_email") or "").strip().lower()) or ""
        tag = r.get("tag") or ""
        rows.append({
            "id": r["reply_message_id"],
            "timestamp": r.get("timestamp"),
            "from_name": r.get("from_name") or "",
            "from_email": r.get("from_email") or "",
            "target_email": r.get("target_email") or "",
            "subject": r.get("subject") or "",
            "snippet": r.get("snippet") or "",
            "sentiment": r.get("sentiment") or "",
            "tag": tag,
            "tag_label": REPLY_TAG_LABELS.get(tag, ""),
            "tagged_at": r.get("tagged_at"),
            "seen_at": r.get("seen_at"),
            "unread": r.get("seen_at") is None,
            "mailbox": r.get("mailbox") or "",
            "company": company,
            "outreach_lead_id": r.get("outreach_lead_id") if lead else None,
            "lead_status": (lead or {}).get("status"),
        })
    return rows


def _filter_clause(filter: str) -> tuple[str, tuple]:
    if filter not in REPLY_FILTERS:
        raise ValueError(f"Unknown filter: {filter!r}")
    if filter == "all":
        return "", ()
    if filter == "unread":
        return "seen_at IS NULL", ()
    if filter == "untagged":
        return "COALESCE(tag, '') = ''", ()
    return "tag = ?", (filter,)


def list_reply_inbox(filter: str = "all", *, limit: int | None = None, offset: int = 0) -> list[dict]:
    """The Replies inbox: genuine replies only, newest first (see _inbox_rows
    for the row shape), optionally one page of `limit` rows from `offset`.
    `filter` is all, unread, untagged or one of REPLY_TAGS; anything else
    raises ValueError."""
    where, params = _filter_clause(filter)
    return _inbox_rows(where, params, limit=limit, offset=offset)


SENT_FILTERS = ("all", "awaiting", "followup_sent", "replied")


def list_sent_outreach(filter: str = "all", *, limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    """The Sent page: every outreach lead whose day 1 went out, newest first,
    with both touches (subject and time from History), the follow-up due time,
    and whether the person replied. Returns (rows, total). filter: all,
    awaiting (day 1 sent, follow-up not yet), followup_sent, replied; anything
    else raises ValueError. Read only."""
    if filter not in SENT_FILTERS:
        raise ValueError(f"unknown sent filter {filter!r}")
    where = {
        "all": "",
        "awaiting": " AND ol.touch2_sent_at IS NULL AND ol.replied_at IS NULL",
        "followup_sent": " AND ol.touch2_sent_at IS NOT NULL",
        "replied": " AND ol.replied_at IS NOT NULL",
    }[filter]
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM outreach_leads ol WHERE ol.touch1_sent_at IS NOT NULL" + where).fetchone()[0]
        rows = [dict(r) for r in conn.execute(
            "SELECT ol.id, ol.company, ol.email, ol.status, ol.inactive_reason, ol.replied_at, "
            "ol.touch1_sent_at, ol.touch2_due_at, ol.touch2_sent_at, "
            "h1.subject AS subject_1, h2.subject AS subject_2 "
            "FROM outreach_leads ol "
            "LEFT JOIN email_history h1 ON h1.id = ol.touch1_history_id "
            "LEFT JOIN email_history h2 ON h2.id = ol.touch2_history_id "
            "WHERE ol.touch1_sent_at IS NOT NULL" + where +
            " ORDER BY ol.touch1_sent_at DESC, ol.id DESC LIMIT ? OFFSET ?",
            (int(limit), max(0, int(offset))))]
        return rows, total
    finally:
        conn.close()


def count_reply_inbox(filter: str = "all") -> int:
    """How many inbox rows `filter` matches (for paging)."""
    where, params = _filter_clause(filter)
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM email_replies WHERE {_GENUINE}"
                            f"{' AND ' + where if where else ''}", params).fetchone()[0]
    finally:
        conn.close()


def get_inbox_reply(reply_id: str) -> dict | None:
    rows = _inbox_rows("reply_message_id = ?", (reply_id,))
    return rows[0] if rows else None


def set_reply_tag(reply_id: str, tag: str) -> dict | None:
    """
    Set (or with "" clear) the owner's tag on a genuine reply. Tagging also
    marks the reply seen. Raises ValueError for a tag outside REPLY_TAGS;
    returns None when no genuine reply has this id.

    Tagging "unsubscribe" adds the reply's sender, the address we mailed and
    everyone who shared a To line with either (get_co_recipients, as the
    /unsubscribe link does) to the suppression list with reason
    reply-tag-unsubscribe, and moves their outreach leads (and the matched
    lead) to unsubscribed (outreach.store.UNSUBSCRIBE_STOPS); every send path checks the
    suppression list, so no further touch goes out. Removing or changing the
    tag later does NOT remove the suppression or restore the lead: an opt out
    is only ever undone by hand.

    Returns the inbox row plus `suppressed` (addresses added) and
    `leads_unsubscribed` (leads changed).

    Order matters: for "unsubscribe" the suppression and the lead changes are
    written first (each retried on "database is locked"), the tag last. A
    failure raises before the tag is written, so the inbox never shows an
    Unsubscribe tag whose suppression is missing; tagging again is safe
    (every step is idempotent).
    """
    tag = (tag or "").strip()
    if tag and tag not in REPLY_TAGS:
        raise ValueError(f"Unknown tag: {tag!r}")
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            f"SELECT reply_message_id, from_email, target_email, outreach_lead_id FROM email_replies "
            f"WHERE reply_message_id = ? AND {_GENUINE}", (reply_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    _, from_email, target_email, lead_id = row

    suppressed: list[str] = []
    changed = 0
    if tag == "unsubscribe":
        addresses: list[str] = []
        for address in (from_email, target_email):
            address = (address or "").strip().lower()
            if not address:
                continue
            for a in [address, *_with_lock_retry(get_co_recipients, address)]:
                if a and a not in addresses:
                    addresses.append(a)
        for address in addresses:
            _with_lock_retry(add_suppression, address, "reply-tag-unsubscribe")
        suppressed = addresses
        from outreach import store as outreach_store

        for address in addresses:
            changed += _with_lock_retry(outreach_store.mark_unsubscribed, address)
        if lead_id is not None:
            changed += _with_lock_retry(outreach_store.mark_unsubscribed_by_id, int(lead_id))
        print(f"[Replies] Unsubscribe tag on {reply_id}: suppressed {len(addresses)} address(es), "
              f"{changed} outreach lead(s) unsubscribed.")

    _with_lock_retry(_write_tag, reply_id, tag)
    result = get_inbox_reply(reply_id) or {}
    result["suppressed"] = suppressed
    result["leads_unsubscribed"] = changed
    return result


# A "database is locked" write (the web app, the scheduler and the reply
# checker share the SQLite file) is retried this many times in all.
_LOCK_RETRIES = 3
_LOCK_RETRY_DELAY_S = 0.5


def _with_lock_retry(fn, *args, **kwargs):
    import time as _time
    for attempt in range(_LOCK_RETRIES):
        try:
            return fn(*args, **kwargs)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or attempt == _LOCK_RETRIES - 1:
                raise
            _time.sleep(_LOCK_RETRY_DELAY_S * (attempt + 1))


def _write_tag(reply_id: str, tag: str) -> None:
    now = _now_utc_sql()
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            "UPDATE email_replies SET tag = ?, tagged_at = ?, seen_at = COALESCE(seen_at, ?) "
            "WHERE reply_message_id = ?", (tag, now if tag else None, now, reply_id))
        conn.commit()
    finally:
        conn.close()


def mark_replies_seen(ids: list[str]) -> int:
    """Set seen_at on these replies (those not seen yet). Returns how many changed."""
    ids = [str(i) for i in (ids or []) if i]
    if not ids:
        return 0
    init_db()
    now = _now_utc_sql()
    conn = sqlite3.connect(DB_PATH)
    try:
        changed = 0
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            changed += conn.execute(
                f"UPDATE email_replies SET seen_at = ? WHERE seen_at IS NULL "
                f"AND reply_message_id IN ({', '.join('?' * len(chunk))})", (now, *chunk)).rowcount
        conn.commit()
        return changed
    finally:
        conn.close()


def unread_reply_count() -> int:
    """Genuine replies not yet seen in the Replies inbox (the navbar badge)."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM email_replies WHERE seen_at IS NULL AND {_GENUINE}").fetchone()[0]
    finally:
        conn.close()


def get_replies():
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM email_replies ORDER BY timestamp DESC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_reply_summary() -> tuple[dict, dict]:
    """
    Reply aggregates indexed two ways: by the Message-ID replied to, and by
    the address we originally mailed.

    Both exist because matching happens both ways — threading headers are
    exact but plenty of clients drop them, in which case the sender's address
    is all there is to go on.
    """
    by_thread: dict = {}
    by_address: dict = {}

    for row in get_replies():
        entry = {
            "replied": not row["is_auto"] and not row["is_bounce"],
            "is_auto": bool(row["is_auto"]),
            "is_bounce": bool(row["is_bounce"]),
            "from_email": row["from_email"],
            "subject": row["subject"],
            "timestamp": row["timestamp"],
        }
        # A real reply outranks an auto-reply or bounce for the same thread:
        # an out-of-office followed by a genuine answer is a genuine answer.
        for index, key in ((by_thread, row["in_reply_to"]), (by_address, row["target_email"])):
            if not key:
                continue
            existing = index.get(key)
            if existing is None or (entry["replied"] and not existing["replied"]):
                index[key] = entry

    return by_thread, by_address


_AGRI_GUESS_PATTERN = re.compile(r"agri|farm|krishi|agro", re.IGNORECASE)
_TEXTILE_GUESS_PATTERN = re.compile(r"textile|fabric|garment|apparel|yarn|weav|cotton", re.IGNORECASE)

# BaseSender._AGRI_CREDIBILITY_LINE/_TEXTILE_CREDIBILITY_LINE are fixed
# phrases this codebase itself writes verbatim into the body — never
# user-typed, never a coincidental word in generic prose — so finding one
# in an old, uncategorized row's body is effectively a confirmed detection
# of that sector, not a guess (2026-09-23, "i have added extra line for
# both agriculture and textile" — the user pointed out this signal exists).
# Only fires when the credibility line was actually opted into per draft,
# so it has low recall (misses agri/textile sends without it) but very
# high precision on the ones it does catch — a useful complement to the
# company/website guess below, which is the opposite tradeoff.
_AGRI_CREDIBILITY_MARKERS = ("metazyne.in", "agriusindia")
_TEXTILE_CREDIBILITY_MARKER = "alpinetexworld.com"


def _guess_category(row: dict) -> tuple[str | None, bool]:
    """
    Best-effort category for a row with no recorded sector/niche at all —
    rows sent before 2026-09-23, when neither was ever captured (see
    log_email's sector/niche params). Never a substitute for the real
    thing: only called when both sector and niche are genuinely blank, and
    the caller (get_email_history) surfaces the result as a separate
    "guessed_category"/"guessed_high_confidence" pair rather than
    backfilling sector/niche themselves, so this can never be mistaken for
    confirmed data or silently overwrite it later.

    Returns (category, high_confidence). Checks the credibility-line
    markers first (near-certain when present — see above), then falls back
    to a looser company/website keyword match (a business's own name or
    domain is usually a direct giveaway — "XYZ Textiles", "sunfarms.com" —
    though this one is a real guess, not a detection, so it's flagged
    high_confidence=False). Deliberately never scans the rest of the body
    for the loose keyword patterns — cold-email prose is long and generic
    enough that "farm" or "weav-" could turn up in an unrelated sentence,
    and the whole feature exists to avoid confidently mislabeling
    something that was never actually recorded.
    """
    body = row.get("body") or ""
    if any(marker in body for marker in _AGRI_CREDIBILITY_MARKERS):
        return "agriculture", True
    if _TEXTILE_CREDIBILITY_MARKER in body:
        return "textile", True

    haystack = f"{row.get('company') or ''} {row.get('website') or ''}"
    if _AGRI_GUESS_PATTERN.search(haystack):
        return "agriculture", False
    if _TEXTILE_GUESS_PATTERN.search(haystack):
        return "textile", False
    return None, False


def _decode_email_list(raw) -> list[str]:
    """extra_emails column (JSON text, or NULL) -> list; never raises."""
    try:
        value = json.loads(raw) if raw else []
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def get_co_recipients(email: str) -> list[str]:
    """
    Every other address that was on the same email's To line as *email* in any
    past send. Used when someone unsubscribes: a shared message has one
    unsubscribe link, so opting out of it opts out everyone who received it.
    """
    email = (email or "").strip().lower()
    if not email:
        return []
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT target_email, extra_emails FROM email_history WHERE extra_emails IS NOT NULL")
    rows = cursor.fetchall()
    conn.close()

    others: set[str] = set()
    for target, raw in rows:
        group = {(target or "").strip().lower()} | {a.strip().lower() for a in _decode_email_list(raw)}
        if email in group:
            others |= group
    others.discard(email)
    others.discard("")
    return sorted(others)


def get_email_history():
    """
    Send log, newest first, with open data merged in.

    Rows sent before open tracking existed (no message_id, or sent with
    tracking off) come back with open_count 0 — which means "never
    measured", not "never read". The frontend distinguishes the two using
    tracking_enabled from /api/history.
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM email_history ORDER BY timestamp DESC")
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()

    from emailer.tracking import tracking_id_for

    summary = get_open_summary()
    replies_by_thread, replies_by_address = get_reply_summary()

    for row in rows:
        row["extra_emails"] = _decode_email_list(row.get("extra_emails"))
        stats = summary.get(tracking_id_for(row.get("message_id") or ""), {})
        row["open_count"] = stats.get("open_count") or 0
        row["automated_count"] = stats.get("automated_count") or 0
        row["first_opened_at"] = stats.get("first_opened_at")
        row["last_opened_at"] = stats.get("last_opened_at")

        reply = replies_by_thread.get(row.get("message_id") or "") or \
            replies_by_address.get((row.get("target_email") or "").strip().lower())
        row["replied"] = bool(reply and reply["replied"])
        row["auto_replied"] = bool(reply and reply["is_auto"])
        row["bounced"] = bool(reply and reply["is_bounce"])
        row["reply_subject"] = reply["subject"] if reply else None
        row["reply_at"] = reply["timestamp"] if reply else None

        # Only guess when there is genuinely nothing recorded — a row with
        # a real niche (even a non-agri/textile one, e.g. "Dentist") is
        # already correctly categorized and must never be overridden by a
        # guess.
        if not row.get("sector") and not row.get("niche"):
            row["guessed_category"], row["guessed_high_confidence"] = _guess_category(row)
        else:
            row["guessed_category"], row["guessed_high_confidence"] = None, False

    return rows


def get_email_history_by_id(history_id: int) -> dict | None:
    """
    One specific past send, for the History tab's "Generate Follow-up"
    button — it needs the exact original subject/body/recipient/message_id
    that one row recorded, not a website-keyed lookup (a lead can have more
    than one send over time, and the button is about a specific email the
    person is looking at).
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM email_history WHERE id = ?", (history_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def get_email_history_by_message_id(message_id: str) -> dict | None:
    """
    Looks up the original send by its RFC Message-ID — what
    main.py:run_followups() has on hand (Sheets stores it as "Message ID"
    on the lead row after /api/send sets it), unlike the History tab's
    Generate Follow-up button which already has the row's own id. Lets the
    automated follow-up job link followup_of and inherit sector/niche the
    same way the manual /api/send-followup path does, rather than logging
    an orphaned row with no category and no link back to what it replied to.
    """
    if not message_id:
        return None
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM email_history WHERE message_id = ? ORDER BY timestamp DESC LIMIT 1", (message_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def _normalise_website_key(website: str) -> str:
    """
    Same loose matching a lead's website needs everywhere else in this
    codebase (see app.py:_audit_cache_key) — lowercased, no trailing slash
    — plus scheme/"www." stripped, since a lead re-scraped in a later
    session can come back as "https://www.x.com" when the email was
    originally sent to "http://x.com" for the same real site.
    """
    if not website:
        return ""
    key = website.strip().lower().rstrip("/")
    key = re.sub(r"^https?://", "", key)
    key = re.sub(r"^www\.", "", key)
    return key


def get_sent_websites_summary() -> dict:
    """
    Most-recent email_history row per normalised website, keyed for the
    dashboard's "already sent" badge — a lead re-searched in a later
    session is a brand-new object in the frontend's `leads` array
    (auditState: 'none'), with nothing to connect it back to a real email
    already sent to that same site months earlier. `email_history` is the
    one durable record of that; this is a read-only GROUP BY over it, no
    schema change.
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, website, company, subject, timestamp FROM email_history "
        "WHERE website IS NOT NULL AND website != '' "
        # id DESC as the tiebreaker, not just timestamp DESC: CURRENT_TIMESTAMP
        # is only second-resolution, so two sends to the same site in the
        # same test/batch can tie on timestamp — id order is what's actually
        # guaranteed to reflect insertion order.
        "ORDER BY timestamp DESC, id DESC"
    )
    rows = cursor.fetchall()
    conn.close()

    summary = {}
    for row in rows:
        key = _normalise_website_key(row["website"])
        if not key or key in summary:
            # Rows are newest-first, so the first hit per key is already
            # the most recent send — a second, older row for the same
            # site is deliberately skipped rather than overwriting it.
            continue
        summary[key] = {
            "id": row["id"],
            "company": row["company"],
            "subject": row["subject"],
            "timestamp": row["timestamp"],
        }
    return summary


def get_drafted_websites_summary() -> dict:
    """
    Most-recent email_drafts row per normalised website, keyed the same way
    as get_sent_websites_summary() — same problem, one step earlier: a lead
    re-searched in a later session is a brand-new object with no way to know
    a draft already sits in email_drafts for that same site, so it would
    otherwise offer "Generate AI Audit & Draft" again as if nothing had run.
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, website, company, timestamp FROM email_drafts "
        "WHERE website IS NOT NULL AND website != '' "
        "ORDER BY timestamp DESC, id DESC"
    )
    rows = cursor.fetchall()
    conn.close()

    summary = {}
    for row in rows:
        key = _normalise_website_key(row["website"])
        if not key or key in summary:
            continue
        summary[key] = {
            "id": row["id"],
            "company": row["company"],
            "timestamp": row["timestamp"],
        }
    return summary


# ---------------------------------------------------------------------------
# Social Media page drafts (schema v9, 2026-09-10)
# ---------------------------------------------------------------------------

def log_social_draft(company, platform, handle, profile_url, channel, target, subject, body, issues):
    """Save one social outreach draft (email / dm / whatsapp) for a profile.
    Returns the new row id. `issues` is the SocialIssue list the copy was
    grounded in, JSON-encoded."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO social_drafts "
        "(company, platform, handle, profile_url, channel, target, subject, body, issues_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (company, platform, handle, profile_url, channel, target, subject, body, json.dumps(issues or [])),
    )
    row_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return row_id


def get_social_drafts():
    """All social drafts, newest first. `issues_json` is decoded back to a
    list under key `issues` (empty list on null or malformed JSON)."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM social_drafts ORDER BY id DESC")
    rows = cursor.fetchall()
    conn.close()
    out = []
    for row in rows:
        d = dict(row)
        try:
            parsed = json.loads(d.get("issues_json") or "[]")
            d["issues"] = parsed if isinstance(parsed, list) else []
        except (ValueError, TypeError):
            d["issues"] = []
        out.append(d)
    return out


def delete_social_draft(draft_id: int):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM social_drafts WHERE id = ?", (draft_id,))
    conn.commit()
    conn.close()


# Below this many sends, a variant's reply rate is noise — a single reply on
# 4 sends reads as 25%, which is meaningless. Reported alongside the numbers
# rather than used to hide them, so the operator can see a variant is still
# accumulating rather than wondering why it vanished.
_MIN_SENDS_FOR_A_MEANINGFUL_RATE = 20


def get_variant_performance() -> list[dict]:
    """
    Reply/open rates grouped by copy variant.

    This is the point of recording `variant` at send time: engagement data
    has been collected for a while (email_opens since 2026-08-06,
    email_replies since the same day) but every email was structurally
    identical and nothing recorded what was tried, so an outcome could never
    be attributed to a decision. Copy could only be argued about, not
    measured.

    Replies are the number that matters — an open is distorted in both
    directions by image pre-fetching and images-off readers (see
    emailer/tracking.py), while a reply is exact. Open rate is returned too,
    but treat it as directional only.

    `enough_data` marks whether a row has cleared
    _MIN_SENDS_FOR_A_MEANINGFUL_RATE. A variant below it is not evidence of
    anything yet, however good or bad its percentage looks.
    """
    rows = get_email_history()

    buckets: dict[str, dict] = {}
    for row in rows:
        key = row.get("variant") or "(unrecorded)"
        bucket = buckets.setdefault(key, {
            "variant": key, "sent": 0, "replied": 0, "opened": 0,
            "bounced": 0, "total_words": 0,
        })
        bucket["sent"] += 1
        # Auto-replies and bounces are deliberately not counted as replies,
        # for the same reason reply_checker.py separates them: an
        # autoresponder proves the address is live, not that a human read it.
        if row.get("replied") and not row.get("auto_replied"):
            bucket["replied"] += 1
        if row.get("open_count"):
            bucket["opened"] += 1
        if row.get("bounced"):
            bucket["bounced"] += 1
        bucket["total_words"] += row.get("body_word_count") or 0

    results = []
    for bucket in buckets.values():
        sent = bucket["sent"]
        results.append({
            **bucket,
            "reply_rate": round(100 * bucket["replied"] / sent, 1) if sent else 0.0,
            "open_rate": round(100 * bucket["opened"] / sent, 1) if sent else 0.0,
            "avg_words": round(bucket["total_words"] / sent) if sent else 0,
            "enough_data": sent >= _MIN_SENDS_FOR_A_MEANINGFUL_RATE,
        })

    # Best reply rate first, but only among variants with enough data —
    # otherwise a 1-of-2 fluke would permanently sit at the top and read as
    # the winner.
    results.sort(key=lambda r: (r["enough_data"], r["reply_rate"], r["sent"]), reverse=True)
    return results

def log_draft(company: str, website: str, target_email: str, subject: str, body: str, image_url: str = "", review_warnings: list[str] | None = None, sector: str = "", niche: str = "", include_automation_pitch: bool = False, extra_emails: list[str] | None = None):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO email_drafts (company, website, target_email, subject, body, image_url, review_warnings, sector, niche, include_automation_pitch, extra_emails) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (company, website, target_email, subject, body, image_url, json.dumps(review_warnings) if review_warnings else None, sector or None, niche or None, 1 if include_automation_pitch else 0,
         json.dumps(extra_emails) if extra_emails else None)
    )
    conn.commit()
    conn.close()

def get_drafts():
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM email_drafts ORDER BY timestamp DESC")
    rows = cursor.fetchall()
    conn.close()
    drafts = [dict(row) for row in rows]
    for draft in drafts:
        draft["extra_emails"] = _decode_email_list(draft.get("extra_emails"))
        raw = draft.get("review_warnings")
        try:
            draft["review_warnings"] = json.loads(raw) if raw else []
        except (TypeError, json.JSONDecodeError):
            draft["review_warnings"] = []
    return drafts

def get_draft_by_website(website: str):
    """
    Fetch the single draft for *website*, or None.

    Exists so the send path can check a draft's own review_warnings and age
    before letting it go out — /api/send receives the subject/body in the
    request, not the draft row, so without this lookup it has no way to know
    the copy it's about to send was flagged during generation.
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM email_drafts WHERE website = ? ORDER BY timestamp DESC LIMIT 1", (website,))
    row = cursor.fetchone()
    conn.close()
    if row is None:
        return None
    draft = dict(row)
    draft["extra_emails"] = _decode_email_list(draft.get("extra_emails"))
    raw = draft.get("review_warnings")
    try:
        draft["review_warnings"] = json.loads(raw) if raw else []
    except (TypeError, json.JSONDecodeError):
        draft["review_warnings"] = []
    return draft

def delete_draft(draft_id: int):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM email_drafts WHERE id = ?", (draft_id,))
    conn.commit()
    conn.close()

def delete_draft_by_website(website: str):
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM email_drafts WHERE website = ?", (website,))
    conn.commit()
    conn.close()

def get_mca_cache(normalised_name: str) -> tuple[bool, dict | None]:
    """
    (found_a_row, data) for a previous MCA lookup of *normalised_name*.

    found_a_row=False means "never looked up" (the caller should query the
    API); True with data=None means "looked up and confidently found
    nothing" (the caller should NOT re-query — a confirmed miss is not the
    same as an unattempted lookup, and re-querying it burns the free tier's
    daily rate limit on a business that was never going to be there).
    """
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT company_data FROM mca_lookup_cache WHERE normalised_name = ?", (normalised_name,))
    row = cursor.fetchone()
    conn.close()
    if row is None:
        return False, None
    raw = row[0]
    try:
        return True, json.loads(raw) if raw else None
    except (TypeError, json.JSONDecodeError):
        return True, None

def set_mca_cache(normalised_name: str, company_data: dict | None) -> None:
    """Record an MCA lookup result — company_data=None records a confident miss."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO mca_lookup_cache (normalised_name, company_data) VALUES (?, ?)",
        (normalised_name, json.dumps(company_data) if company_data else None),
    )
    conn.commit()
    conn.close()

