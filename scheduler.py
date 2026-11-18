"""
Scheduler: runs lead ingestion, the reply check and the outreach follow-up
automatically.

The old Sheets drip (main.run_followups) and the Sheets batch sender
(main.run_batch) are no longer scheduled (outreach rework, spec section 8):
cold first touches start only from the Outreach tab's batch, and the only
automated email is the outreach day 4 follow-up (outreach/sequence.py). The
functions stay in main.py for manual use.
"""

import asyncio
import functools
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from scrapers.google_maps import GoogleMapsScraper
from scrapers.shopify_dork import ShopifyDorkScraper
from scrapers.startup_dork import StartupDorkScraper
from scrapers.apollo_free import ApolloFreeScraper
from scrapers.indiamart_dork import IndiaMartDorkScraper
from scrapers.krishi_maharashtra import KrishiMaharashtraScraper
from storage.sheets import SheetsStorage
from warmup_send import run_warmup
from emailer.reply_checker import check_replies, mailbox_labels
import config


def _safe_check_replies():
    """
    Wrapped so one bad IMAP session (a transient auth hiccup, a network
    blip) logs and moves on rather than leaving the day's reply-check
    silently skipped with no trace — and, more importantly, never crashes
    the scheduler process itself, which would take the follow-up and
    batch-send jobs down with it.
    """
    try:
        summary = check_replies()
        print(f"[Replies] Daily check: {summary}")
    except Exception as e:
        print(f"[Replies] Daily check failed (non-fatal): {e}")


# Outreach follow-up runs: twice a weekday; a run skipped because another
# process held the outreach lease is retried every 15 minutes until 18:00 IST.
FOLLOWUP_RUN_TIMES_IST = ((10, 30), (15, 30))
FOLLOWUP_RETRY_MINUTES = 15
FOLLOWUP_RETRY_UNTIL_IST = (18, 0)
_IST = ZoneInfo("Asia/Kolkata")
# A job that could not start on time (the process was busy or restarting)
# still runs if it is at most this late, instead of being silently skipped
# (APScheduler's default grace is one second).
MISFIRE_GRACE_S = 300


def _now_ist() -> datetime:
    return datetime.now(_IST)


def _safe_outreach_followups(scheduler=None, now=_now_ist):
    """
    The outreach day 4 follow-up run (outreach/sequence.run_due_followups).
    It scans the reply mailboxes itself right before every send and holds
    the shared outreach lease, so a web app process running follow-ups or a
    day 1 batch at the same moment never sends the same follow-up twice.
    When it was skipped as busy (another process held the lease), it is
    retried in FOLLOWUP_RETRY_MINUTES as long as that is no later than
    18:00 IST. Never raises: one bad run must not take the scheduler down.
    """
    summary = None
    try:
        from outreach import sequence
        summary = sequence.run_due_followups()
        print(f"[Outreach] Scheduled follow-up run: {summary}")
    except Exception as e:
        print(f"[Outreach] Scheduled follow-up run failed (non-fatal): {e}")
    if scheduler is None or not isinstance(summary, dict) or summary.get("skipped") != "busy":
        return
    try:
        current = now()
        retry_at = current + timedelta(minutes=FOLLOWUP_RETRY_MINUTES)
        local = retry_at.astimezone(_IST)
        until = local.replace(hour=FOLLOWUP_RETRY_UNTIL_IST[0], minute=FOLLOWUP_RETRY_UNTIL_IST[1],
                              second=0, microsecond=0)
        if local.date() != current.astimezone(_IST).date() or local > until:
            print("[Outreach] Follow-ups were busy; no retry after 18:00 IST, the next scheduled run picks them up.")
            return
        scheduler.add_job(
            functools.partial(_safe_outreach_followups, scheduler, now),
            DateTrigger(run_date=retry_at),
            name="outreach_followups_retry",
            misfire_grace_time=MISFIRE_GRACE_S,
        )
        print(f"[Outreach] Follow-ups were busy; retrying at {local.strftime('%H:%M')} IST.")
    except Exception as e:
        print(f"[Outreach] Could not schedule the follow-up retry: {e}")


async def ingest_leads():
    """
    Scrape leads from Google Maps and Apollo and append them to the CRM.
    """
    print("--- Starting Lead Ingestion ---")

    try:
        sheets = SheetsStorage()

        # Select scraper based on LEAD_SOURCE in config
        source = config.LEAD_SOURCE
        if source == "ecommerce":
            scraper = ShopifyDorkScraper()
            niches = ["skincare", "apparel", "jewelry", "home decor", "supplements"]
        elif source == "startups":
            scraper = StartupDorkScraper()
            niches = ["ai", "fintech", "saas", "healthtech", "edtech"]
        elif source == "b2b":
            scraper = ApolloFreeScraper()
            niches = ["software", "marketing agency", "recruiting", "consulting"]
        elif source == "agriculture":
            scraper = IndiaMartDorkScraper()
            niches = [
                "agricultural equipment dealer", "fertilizer supplier",
                "seed company", "cold storage", "tractor spare parts",
            ]
        elif source == "agriculture_gov":
            # A fixed government dataset (licensed seed dealers), not a niche
            # search — scrape() takes no niche, so this uses a dedicated
            # branch below instead of the per-niche loop.
            scraper = KrishiMaharashtraScraper()
            niches = None
        else: # Default to maps
            scraper = GoogleMapsScraper()
            niches = [
                ("digital marketing agency", "Mumbai"),
                ("d2c brand", "Mumbai"),
                ("restaurant", "Mumbai"),
                ("fashion brand", "Mumbai")
            ]

    except Exception as e:
        print(f"Failed to initialize ingestion components: {e}")
        return

    if source == "agriculture_gov":
        print("Scraping Krishi Maharashtra (licensed seed dealers)...")
        for lead in scraper.scrape(limit=200):
            sheets.add_lead(lead)
        print("--- Lead Ingestion Complete ---")
        return

    # Ingest from selected source
    for niche in niches:
        if source == "maps":
            niche_query, city = niche
            print(f"Scraping Maps: {niche_query} in {city}...")
            leads = await scraper.scrape_google_maps(niche_query, city, limit=50)
        else:
            print(f"Scraping {source}: {niche}...")
            try:
                leads = scraper.scrape(niche, limit=50)
            except Exception as e:
                # ApolloFreeScraper.scrape raises on a refused request as of
                # 2026-09-27 (an invalid key used to look identical to an
                # empty result in the UI). That is right for an interactive
                # search, but this is an unattended batch: one bad niche must
                # not abandon the remaining niches or kill the nightly job.
                print(f"Scraping {source} for {niche!r} failed, skipping: {e}")
                continue

        for lead in leads:
            sheets.add_lead(lead)

    print("--- Lead Ingestion Complete ---")


def _enforce_send_readiness():
    """
    The scheduler is its own process with its own sender (main.ses), built
    from the env vars of THIS start. If sending is on but that sender is not
    the ready outreach mailbox any more, pause sending (and log why) before
    any job can run.
    """
    import main
    from emailer import send_guard

    try:
        send_guard.pause_if_not_ready(live_from=getattr(main.ses, "from_email", "") or "")
    except Exception as e:
        print(f"[SendGuard] Readiness check at scheduler start failed: {e}")


def start_scheduler():
    """
    Start the blocking APScheduler.
    """
    _enforce_send_readiness()
    scheduler = BlockingScheduler(timezone="Asia/Kolkata")
    
    # 1) Check for replies Mon-Fri at 8:55 AM IST. The outreach follow-up
    # scans again right before every send (it never relies on this one), so
    # this is the daily refresh of the Replies data. Gated on a mailbox
    # actually being configured so it doesn't fire (and log a failure every
    # single day) on a deployment that never set one up: either the outreach
    # mailbox (OUTREACH_IMAP_*) or the legacy IMAP_* one.
    legacy_imap = config.IMAP_HOST and config.IMAP_USER and config.IMAP_PASSWORD
    if legacy_imap or "outreach" in mailbox_labels():
        scheduler.add_job(
            _safe_check_replies,
            CronTrigger(day_of_week="mon-fri", hour=8, minute=55),
            name="check_replies_weekdays",
            misfire_grace_time=MISFIRE_GRACE_S,
        )
        print("Reply checking enabled: daily at 08:55 IST.")
    else:
        print("Reply checking NOT configured (OUTREACH_IMAP_* or IMAP_HOST/IMAP_USER/IMAP_PASSWORD): "
              "the outreach follow-up will not send until the outreach mailbox can be scanned.")

    # 2) Outreach day 4 follow-ups Mon-Fri at 10:30 and 15:30 IST (due from
    # 10:00 IST on day 4). The run refuses while paused, on weekends, outside
    # 09:00 to 19:00 IST, when the reply scan fails, and while another process
    # holds the outreach lease (then it is retried every 15 minutes until 18:00).
    for hour, minute in FOLLOWUP_RUN_TIMES_IST:
        scheduler.add_job(
            functools.partial(_safe_outreach_followups, scheduler),
            CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute),
            name=f"outreach_followups_weekdays_{hour:02d}{minute:02d}",
            misfire_grace_time=MISFIRE_GRACE_S,
        )

    # 3) Ingest new leads every Sunday at 8:00 PM IST
    scheduler.add_job(
        lambda: asyncio.run(ingest_leads()),
        CronTrigger(day_of_week="sun", hour=20, minute=0),
        name="ingest_leads_sunday",
        misfire_grace_time=MISFIRE_GRACE_S,
    )

    # 4) Reputation warm-up send, once daily — opt-in via WARMUP_ENABLED so
    # deploying this scheduler doesn't silently start sending warm-up mail.
    # This replaces a local Task Scheduler entry that only fired while that
    # machine happened to be on (see CLAUDE.md §13, 2026-08-06 entry) — this
    # process running at all already requires being deployed as its own
    # always-on Railway service (see config.py's WARMUP_ENABLED comment and
    # CLAUDE.md §12), which is the actual fix for that reliability gap.
    if config.WARMUP_ENABLED:
        scheduler.add_job(
            run_warmup,
            CronTrigger(hour=config.WARMUP_HOUR, minute=0),
            name="warmup_send_daily",
            misfire_grace_time=MISFIRE_GRACE_S,
        )
        print(f"Warm-up sending enabled: daily at {config.WARMUP_HOUR:02d}:00 IST.")

    print("Scheduler running (Asia/Kolkata timezone). Press Ctrl+C to exit.")
    scheduler.start()


if __name__ == "__main__":
    start_scheduler()
