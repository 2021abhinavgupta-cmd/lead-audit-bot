"""Task 9 re-review carry-overs: the follow-up clock and its hours window,
the pre send scan's look back, DSN and noreply handling, domain matched
replies before day 1, stray IMAP responses, scheduler misfire grace and the
free mail domain list.

No network: FakeIMAP stand-ins, a recording sender, a temp database.
"""
import time
from datetime import datetime, timedelta, timezone

import pytest

import config
from emailer import reply_checker
from outreach import sequence, store
from storage import db
from test_outreach_sequence import (  # noqa: F401  (env is a fixture)
    DUE_NOW, TOUCH1_AT, DsnIMAP, FakeScheduler, MimeSender, ReplyCheck, Sleeps, _dsn_body, _dsn_headers,
    _outreach_imap, _run, _sent_1, env,
)
from test_reply_detection import FakeIMAP, _raw


# ---------------------------------------------------------------- M1 noreply "delay" is a reply

async def test_a_threaded_noreply_reply_about_a_delay_is_a_reply_not_a_bounce(env, monkeypatch):
    lead = await _sent_1()
    _outreach_imap(monkeypatch, [_raw(**{
        "Message-ID": "<t1@helpdesk.glowco.in>", "In-Reply-To": lead["touch1_message_id"],
        "From": "Glow Co Support <noreply@glowco.in>", "Subject": "Re: sorry for the delay"})])
    summary = reply_checker.check_replies()
    assert summary["replies"] == 1 and summary["bounces"] == 0
    assert store.get_lead(lead["id"])["status"] == "replied_manual"
    assert not db.has_bounce_for(lead["email"])
    sender = MimeSender()
    assert _run(sender)["sent"] == [] and sender.sent == []


def test_parse_dsn_subject_fallback_only_for_a_mail_system_or_a_report():
    human = reply_checker.parse_dsn("Sorry for the delay, we will reply soon.",
                                    {"from": "noreply@glowco.in", "subject": "Re: sorry for the delay"})
    assert human["is_dsn"] is False
    daemon = reply_checker.parse_dsn("", {"from": "Mail Delivery <mailer-daemon@googlemail.com>",
                                          "subject": "Delivery delayed"})
    assert daemon["is_dsn"] is True and daemon["hard"] is False
    report = reply_checker.parse_dsn("", {"from": "notices@relay.example", "subject": "Warning: delayed",
                                          "content-type": "multipart/report; report-type=delivery-status"})
    assert report["is_dsn"] is True and report["hard"] is False


# ---------------------------------------------------------------- M2 the clock

def test_real_sleeps_are_not_counted_twice():
    start = datetime(2026, 11, 19, 5, 0, tzinfo=timezone.utc)
    clock = sequence._Clock(start, time.sleep)
    clock.sleep(0.2)
    elapsed = (clock.now() - start).total_seconds()
    assert 0.2 <= elapsed < 0.35


def test_a_fake_sleep_still_advances_the_clock():
    start = datetime(2026, 11, 19, 5, 0, tzinfo=timezone.utc)
    clock = sequence._Clock(start, Sleeps())
    clock.sleep(600)
    assert (clock.now() - start).total_seconds() >= 600


# ---------------------------------------------------------------- M3 hours re-checked after the scan

async def test_a_reply_scan_that_crosses_19_00_sends_nothing(env, monkeypatch):
    lead = await _sent_1()
    fake = {"t": 1000.0}
    monkeypatch.setattr(sequence, "_monotonic", lambda: fake["t"])
    start = datetime(2026, 11, 19, 13, 29, tzinfo=timezone.utc)   # Thu 18:59 IST, day 4

    def slow_scan():
        fake["t"] += 120   # the scan takes two minutes: it is now 19:01 IST
        reply_checker._record_scan_ok("outreach")
        return {"mailboxes": {"outreach": "ok"}}

    sender = MimeSender()
    result = sequence.run_due_followups(now=start, sender=sender, check_replies_fn=slow_scan, sleep=Sleeps(),
                                        rng=lambda a, b: a)
    assert sender.sent == []
    assert result["stop"] == "outside_hours" and lead["id"] in result["deferred"]
    assert store.get_lead(lead["id"])["status"] == "sent_1"


# ---------------------------------------------------------------- L1 the scan looks back to day 1

def test_since_is_never_later_than_the_bound(env):
    bound = datetime(2026, 11, 16, 4, 30, tzinfo=timezone.utc)
    assert reply_checker._since("nobox", 1, True, since_at_most=bound) == "15-Nov-2026"


async def test_the_followup_scan_reaches_back_to_the_earliest_day1(env, monkeypatch):
    await _sent_1()
    calls = []

    def fake_check(**kw):
        calls.append(kw)
        reply_checker._record_scan_ok("outreach")
        return {"mailboxes": {"outreach": "ok"}}

    monkeypatch.setattr(reply_checker, "check_replies", fake_check)
    sequence.run_due_followups(now=DUE_NOW, sender=MimeSender(), sleep=Sleeps(), rng=lambda a, b: a)
    assert calls and all(c.get("incremental") is True for c in calls)
    assert all(c.get("since_at_most") == TOUCH1_AT for c in calls)


# ---------------------------------------------------------------- L2 domain match needs Date >= day 1

async def test_an_unthreaded_domain_reply_dated_before_day1_does_not_count(env, monkeypatch):
    lead = await _sent_1()
    # More than 24 hours before day 1 (16 Nov 04:30 UTC).
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<old@glowco.in>", "From": "Ops <ops@glowco.in>",
                                         "Subject": "invoice", "Date": "Sat, 14 Nov 2026 10:00:00 +0000"})])
    summary = reply_checker.check_replies()
    assert summary["replies"] == 0
    assert store.get_lead(lead["id"])["status"] == "sent_1"


async def test_a_domain_reply_dated_within_24_hours_before_day1_counts(env, monkeypatch):
    """A sender's clock or time zone can be off: a day of grace."""
    lead = await _sent_1()
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<skew@glowco.in>", "From": "Ops <ops@glowco.in>",
                                         "Subject": "your email", "Date": "Sun, 15 Nov 2026 10:00:00 +0000"})])
    assert reply_checker.check_replies()["replies"] == 1
    assert store.get_lead(lead["id"])["status"] == "replied_manual"


async def test_an_unthreaded_domain_reply_dated_after_day1_counts(env, monkeypatch):
    lead = await _sent_1()
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<new@glowco.in>", "From": "Ops <ops@glowco.in>",
                                         "Subject": "your email", "Date": "Tue, 17 Nov 2026 10:00:00 +0530"})])
    assert reply_checker.check_replies()["replies"] == 1
    assert store.get_lead(lead["id"])["status"] == "replied_manual"


# ---------------------------------------------------------------- L3 a DSN about another recipient

async def test_a_dsn_for_another_recipient_does_not_mark_the_lead_bounced(env, monkeypatch):
    lead = await _sent_1()
    imap = _outreach_imap(monkeypatch, [_dsn_headers()], DsnIMAP)
    imap.bodies = [_dsn_body("copies@old-archive.example", lead["touch1_message_id"])]
    summary = reply_checker.check_replies()
    assert summary["bounces"] == 1
    assert store.get_lead(lead["id"])["status"] == "sent_1"
    assert not db.has_bounce_for(lead["email"])
    assert db.has_bounce_for("copies@old-archive.example")


# ---------------------------------------------------------------- L4 stray untagged FETCH responses

class StrayIMAP(FakeIMAP):
    """Puts an unsolicited FETCH response for another message first."""

    def fetch(self, number, command):
        self.fetch_commands.append(command)
        n = int(number)
        stray = (b"99 (FLAGS (\\Seen) BODY[HEADER] {40}", _raw(**{"Message-ID": "<stray@x>", "From": "x@y.z"}))
        return ("OK", [stray, b")", (f"{n} (BODY[HEADER]".encode(), StrayIMAP.messages[n - 1]), b")"])


async def test_a_stray_fetch_response_is_ignored(env, monkeypatch):
    lead = await _sent_1()
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<r@glowco.in>", "In-Reply-To": lead["touch1_message_id"],
                                         "From": "Asha <founder@glowco.in>", "Subject": "Re: hi"})], StrayIMAP)
    summary = reply_checker.check_replies()
    assert summary["replies"] == 1 and summary["mailboxes"]["outreach"] == "ok"
    assert store.get_lead(lead["id"])["status"] == "replied_manual"


def test_pick_fetch_needs_the_requested_number():
    data = [(b"3 (FLAGS (\\Seen))", b"x"), b")", (b"12 (BODY[TEXT] {3}", b"abc"), b")"]
    assert reply_checker._pick_fetch(data, b"12") == b"abc"
    assert reply_checker._pick_fetch(data, "12") == b"abc"
    assert reply_checker._pick_fetch(data, b"1") is None


# ---------------------------------------------------------------- L5 misfire grace

def test_every_scheduler_job_has_a_misfire_grace(monkeypatch):
    import scheduler
    fake = FakeScheduler()
    monkeypatch.setattr(scheduler, "BlockingScheduler", lambda **k: fake)
    monkeypatch.setattr(scheduler, "_enforce_send_readiness", lambda: None)
    monkeypatch.setattr(config, "WARMUP_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "IMAP_HOST", "imap.example", raising=False)
    monkeypatch.setattr(config, "IMAP_USER", "u", raising=False)
    monkeypatch.setattr(config, "IMAP_PASSWORD", "p", raising=False)
    scheduler.start_scheduler()
    assert fake.jobs and all(j.get("misfire_grace_time") == 300 for j in fake.jobs)


def test_the_busy_retry_has_a_misfire_grace(monkeypatch):
    import scheduler
    fake = FakeScheduler()
    now = datetime(2026, 11, 19, 11, 0, tzinfo=sequence.IST)
    monkeypatch.setattr(sequence, "run_due_followups", lambda **k: {"skipped": "busy"})
    scheduler._safe_outreach_followups(fake, now=lambda: now)
    [job] = fake.jobs
    assert job["misfire_grace_time"] == 300


# ---------------------------------------------------------------- L7 failing message is named

def test_a_message_that_always_fails_is_named_in_the_mailbox_error(env, monkeypatch):
    db.log_email("Acme", "acme.in", "lead@acme.in", "kshitij@outreach-mmga.example", "S", "B",
                 message_id="<sent@x>")
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<broken@acme.in>", "In-Reply-To": "<sent@x>",
                                         "From": "lead@acme.in", "Subject": "Re: S"})])

    def broken(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(reply_checker, "_record_message", broken)
    with pytest.raises(Exception) as excinfo:
        reply_checker.check_replies()
    assert "<broken@acme.in>" in str(excinfo.value)
    assert "#1" in str(excinfo.value)


# ---------------------------------------------------------------- free mail domains

@pytest.mark.parametrize("domain", ["protonmail.ch", "indiatimes.com", "sify.com", "vsnl.net",
                                    "emirates.net.ae", "eim.ae"])
def test_more_free_mail_domains(domain):
    assert reply_checker.is_free_mail_domain(domain)


async def test_an_indiatimes_reply_is_not_matched_by_domain(env, monkeypatch):
    lead = await _sent_1()
    store.update_lead(lead["id"], email="asha.glow@indiatimes.com")
    _outreach_imap(monkeypatch, [_raw(**{"Message-ID": "<a@indiatimes.com>", "From": "someone@indiatimes.com",
                                         "Subject": "hello"})])
    reply_checker.check_replies()
    assert store.get_lead(lead["id"])["status"] == "sent_1"
