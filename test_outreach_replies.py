"""Replies inbox (Task 10): owner tags (Hot / Follow-up / Not Now /
Unsubscribe / Meeting booked) that survive a rescan, a 280 character de-quoted
snippet, the Unsubscribe tag suppressing every address of that conversation,
the unread badge count, and the weekly analytics table (day 1 cohort weeks,
Monday 00:00 IST).

No network and no real mailbox: the IMAP connection is the FakeIMAP of
test_reply_detection.py with a separate body per message; the database is a
temp file (db.DB_PATH monkeypatched).
"""
import imaplib
import sqlite3
from datetime import datetime, timezone

import pytest

import config
from emailer import reply_checker
from emailer.tracking import tracking_id_for
from import_test_support import client_with_key, make_outreach_ready, use_temp_db
from outreach import analytics, store
from storage import db
from test_reply_detection import FakeIMAP, _raw

FROM = "kshitij@outreach-mmga.example"
# Thursday 26 Nov 2026, 12:00 IST.
NOW = datetime(2026, 11, 26, 6, 30, tzinfo=timezone.utc)


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    make_outreach_ready(monkeypatch, FROM)
    monkeypatch.setattr(config, "EMAIL_OPEN_TRACKING", False, raising=False)
    monkeypatch.setattr(config, "APP_BASE_URL", "", raising=False)
    return tmp_path


@pytest.fixture
def client(env, monkeypatch):
    return client_with_key(monkeypatch)


def _set_timestamp(table: str, row_id, ts: str, key: str = "id") -> None:
    conn = sqlite3.connect(db.DB_PATH)
    try:
        conn.execute(f"UPDATE {table} SET timestamp = ? WHERE {key} = ?", (ts, row_id))
        conn.commit()
    finally:
        conn.close()


def _day1(company: str, email: str, ts: str, *, variant="outreach-d1-india", extra=None, lead=True) -> dict:
    """A day 1 History row sent at `ts` (UTC) and, with `lead`, its outreach lead in sent_1."""
    msgid = f"<d1-{email}@outreach-mmga.example>"
    history_id = db.log_email(company, f"{company.lower().replace(' ', '')}.in", email, FROM, "Hi", "Body",
                              message_id=msgid, variant=variant, extra_emails=extra)
    _set_timestamp("email_history", history_id, ts)
    lead_id = None
    if lead:
        lead_id = store.create_lead({
            "company": company, "email": email, "instagram_handle": company.lower().replace(" ", ""),
            "status": "sent_1", "touch1_history_id": history_id, "touch1_message_id": msgid,
            "touch1_sent_at": ts,
        })
    return {"history_id": history_id, "message_id": msgid, "lead_id": lead_id, "email": email}


def _reply(rid: str, sent: dict, *, sender=None, tag=None, auto=False, bounce=False, snippet="Sounds good",
           lead=True):
    db.log_reply(rid, sent["message_id"], sender or sent["email"], sent["email"], "Re: Hi",
                 is_auto=auto, is_bounce=bounce, snippet=snippet, from_name="Asha Rao", mailbox="outreach",
                 outreach_lead_id=sent["lead_id"] if lead else None)
    if tag:
        db.set_reply_tag(rid, tag)


# ---------------------------------------------------------------- schema v25

V25_COLUMNS = {"from_name", "snippet", "tag", "tagged_at", "seen_at", "outreach_lead_id", "mailbox"}


def _columns(table: str) -> set:
    conn = sqlite3.connect(db.DB_PATH)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


def _user_version() -> int:
    conn = sqlite3.connect(db.DB_PATH)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def test_v25_migration_rerunnable(env):
    assert V25_COLUMNS <= _columns("email_replies")
    assert _user_version() >= 25
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("PRAGMA user_version = 24")
    conn.commit()
    conn.close()
    db.init_db()  # a rerun over columns that already exist must not fail
    assert V25_COLUMNS <= _columns("email_replies")
    assert _user_version() >= 25


def test_v25_marks_replies_recorded_before_it_as_seen(env):
    """Replies already shown in History before the inbox existed do not light
    up the new reply badge."""
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("DROP INDEX IF EXISTS idx_email_replies_lead")
    for name in V25_COLUMNS:
        conn.execute(f"ALTER TABLE email_replies DROP COLUMN {name}")
    conn.execute("INSERT INTO email_replies (reply_message_id, from_email, target_email) "
                 "VALUES ('<old@x>', 'a@acme.in', 'a@acme.in')")
    conn.execute("PRAGMA user_version = 24")
    conn.commit()
    conn.close()
    db.init_db()
    assert db.unread_reply_count() == 0
    db.log_reply("<new@x>", "", "b@acme.in", "b@acme.in", "Re: hi")
    assert db.unread_reply_count() == 1


# ---------------------------------------------------------------- log_reply upsert

def test_rescan_keeps_tag_and_seen(env):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    _reply("<r1@glowco.in>", sent, snippet="Yes, tell me more")
    db.set_reply_tag("<r1@glowco.in>", "hot")
    db.mark_replies_seen(["<r1@glowco.in>"])
    before = db.list_reply_inbox()[0]
    # The next scan sees the same reply again (and this time the body fetch failed).
    db.log_reply("<r1@glowco.in>", sent["message_id"], sent["email"], sent["email"], "Re: Hi",
                 sentiment="", snippet="", mailbox="outreach")
    after = db.list_reply_inbox()[0]
    assert after["tag"] == "hot" and after["tagged_at"] == before["tagged_at"]
    assert after["seen_at"] == before["seen_at"] and after["unread"] is False
    assert after["snippet"] == "Yes, tell me more"   # an empty rescan never wipes the snippet
    assert after["from_name"] == "Asha Rao"
    assert after["timestamp"] == before["timestamp"]
    assert len(db.get_replies()) == 1


def test_rescan_updates_scan_fields(env):
    db.log_reply("<r1@x>", "", "a@acme.in", "a@acme.in", "Re: hi", sentiment="neutral", snippet="old")
    db.log_reply("<r1@x>", "<sent@x>", "a@acme.in", "a@acme.in", "Re: hi", sentiment="positive", snippet="new",
                 outreach_lead_id=7)
    row = db.get_replies()[0]
    assert row["in_reply_to"] == "<sent@x>" and row["sentiment"] == "positive"
    assert row["snippet"] == "new" and row["outreach_lead_id"] == 7


# ---------------------------------------------------------------- snippet

def test_snippet_is_dequoted_and_capped():
    gmail = ("Hi Kshitij,\r\n\r\nYes   this is useful.\r\nCan we talk on Friday?\r\n\r\n"
             "On Mon, 16 Nov 2026 at 10:00, Kshitij Gupta <kshitij@outreach-mmga.example>\r\nwrote:\r\n"
             "> Glow Co, one thing I noticed\r\n> the bio link\r\n")
    assert reply_checker._snippet(gmail) == "Hi Kshitij, Yes this is useful. Can we talk on Friday?"

    one_line_header = "Sure.\nOn Tue, Nov 17, 2026 at 9:12 AM Kshitij <k@x.example> wrote:\n> quoted"
    assert reply_checker._snippet(one_line_header) == "Sure."

    outlook = ("Not right now, thanks.\r\n\r\n________________________________\r\n"
               "From: Kshitij Gupta <k@x.example>\r\nSent: Monday\r\nSubject: hi\r\n\r\nour pitch")
    assert reply_checker._snippet(outlook) == "Not right now, thanks."

    original = "Please call me.\n-----Original Message-----\nFrom: k@x.example\nour pitch"
    assert reply_checker._snippet(original) == "Please call me."

    assert reply_checker._snippet("Tom &amp; Jerry&nbsp;said yes") == "Tom & Jerry said yes"

    long_text = "word " * 200
    snippet = reply_checker._snippet(long_text)
    assert len(snippet) <= 280 and snippet == ("word " * 200).strip()[:280].rstrip()
    assert reply_checker._snippet("x" * 500) == "x" * 280
    assert reply_checker._snippet("") == "" and reply_checker._snippet(None) == ""


class BodyIMAP(FakeIMAP):
    """FakeIMAP whose BODY.PEEK[TEXT] fetch returns a separate body per message."""

    bodies: list = []

    def fetch(self, number, command):
        self.fetch_commands.append(command)
        if "TEXT" in command:
            return ("OK", [(f"{int(number)} (BODY[TEXT]".encode(), BodyIMAP.bodies[int(number) - 1]), b")"])
        return ("OK", [(f"{int(number)} (BODY[HEADER]".encode(), BodyIMAP.messages[int(number) - 1]), b")"])


def test_check_replies_stores_name_snippet_mailbox_and_lead(env, monkeypatch):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    FakeIMAP.messages = BodyIMAP.messages = [_raw(**{
        "Message-ID": "<r1@glowco.in>", "In-Reply-To": sent["message_id"],
        "From": "=?UTF-8?B?QXNoYSBSYW8=?= <founder@glowco.in>", "Subject": "Re: Hi",
        "Content-Type": 'multipart/alternative; boundary="b1"',
    })]
    BodyIMAP.bodies = [(
        "--b1\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\nYes, interested. Send the details.\r\n\r\n"
        "On Mon, 16 Nov 2026 at 10:00, Kshitij <kshitij@outreach-mmga.example> wrote:\r\n> pitch\r\n"
        "--b1\r\nContent-Type: text/html; charset=UTF-8\r\n\r\n<p>Yes, interested.</p>\r\n--b1--\r\n"
    ).encode()]
    BodyIMAP.instances = []
    monkeypatch.setattr(imaplib, "IMAP4_SSL", BodyIMAP)
    monkeypatch.setattr(config, "IMAP_HOST", "", raising=False)
    monkeypatch.setattr(reply_checker, "_mark_replied_in_sheet", lambda *a, **k: None)
    summary = reply_checker.check_replies()
    assert summary["replies"] == 1
    row = db.list_reply_inbox()[0]
    assert row["from_name"] == "Asha Rao"
    assert row["snippet"] == "Yes, interested. Send the details."
    assert row["mailbox"] == "outreach"
    assert row["outreach_lead_id"] == sent["lead_id"] and row["company"] == "Glow Co"
    assert row["unread"] is True and row["tag"] == ""
    assert store.get_lead(sent["lead_id"])["status"] == "replied_manual"


# ---------------------------------------------------------------- inbox

def test_inbox_excludes_auto_replies_and_bounces_and_shows_company(env):
    lead_sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    legacy = _day1("Acme Clinic", "info@acmeclinic.in", "2026-11-16 04:30:00", variant="ai-v1", lead=False)
    _reply("<r-lead@glowco.in>", lead_sent)
    _reply("<r-legacy@acme.in>", legacy, lead=False)
    _reply("<ooo@glowco.in>", lead_sent, auto=True)
    _reply("<dsn@google.com>", lead_sent, sender="mailer-daemon@googlemail.com", bounce=True)
    rows = db.list_reply_inbox()
    by_id = {r["id"]: r for r in rows}
    assert set(by_id) == {"<r-lead@glowco.in>", "<r-legacy@acme.in>"}
    assert by_id["<r-lead@glowco.in>"]["company"] == "Glow Co"
    assert by_id["<r-lead@glowco.in>"]["lead_status"] == "sent_1"
    assert by_id["<r-legacy@acme.in>"]["company"] == "Acme Clinic"
    assert by_id["<r-legacy@acme.in>"]["outreach_lead_id"] is None
    assert db.unread_reply_count() == 2


def test_inbox_filters(env, client):
    a = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    b = _day1("Bloom", "hello@bloom.in", "2026-11-16 04:30:00")
    _reply("<ra@x>", a, tag="hot")
    _reply("<rb@x>", b)
    db.mark_replies_seen(["<rb@x>"])
    ids = lambda f: {r["id"] for r in client.get(f"/api/outreach/replies?filter={f}").json()["replies"]}
    assert ids("all") == {"<ra@x>", "<rb@x>"}
    assert ids("hot") == {"<ra@x>"}
    assert ids("untagged") == {"<rb@x>"}
    # Tagging a reply counts as having seen it.
    assert ids("unread") == set()
    body = client.get("/api/outreach/replies").json()
    assert [t["value"] for t in body["tags"]] == list(db.REPLY_TAGS)
    assert client.get("/api/outreach/replies?filter=nonsense").status_code == 422


# ---------------------------------------------------------------- tags

def test_unsubscribe_tag_suppresses_sender_recipient_and_co_recipients_and_marks_lead(env, client):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00", extra=["info@glowco.in"])
    store.update_lead(sent["lead_id"], status="replied_manual")
    _reply("<r1@glowco.in>", sent, sender="ceo@glowco.in")
    r = client.post("/api/outreach/replies/tag", json={"id": "<r1@glowco.in>", "tag": "unsubscribe"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply"]["tag"] == "unsubscribe"
    for address in ("ceo@glowco.in", "founder@glowco.in", "info@glowco.in"):
        assert db.is_suppressed(address), address
    assert set(body["suppressed"]) == {"ceo@glowco.in", "founder@glowco.in", "info@glowco.in"}
    assert store.get_lead(sent["lead_id"])["status"] == "unsubscribed"


def test_unsubscribe_tag_stops_a_lead_still_in_its_sequence(env):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    other = store.create_lead({"company": "Glow Co", "email": "founder@glowco.in", "instagram_handle": "glowco2",
                               "status": "queued"})
    db.log_reply("<r1@glowco.in>", sent["message_id"], sent["email"], sent["email"], "Re: Hi")
    db.set_reply_tag("<r1@glowco.in>", "unsubscribe")
    assert store.get_lead(sent["lead_id"])["status"] == "unsubscribed"
    assert store.get_lead(other)["status"] == "unsubscribed"


def test_removing_unsubscribe_tag_keeps_suppression(env, client):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    _reply("<r1@glowco.in>", sent)
    client.post("/api/outreach/replies/tag", json={"id": "<r1@glowco.in>", "tag": "unsubscribe"})
    r = client.post("/api/outreach/replies/tag", json={"id": "<r1@glowco.in>", "tag": ""})
    assert r.status_code == 200 and r.json()["reply"]["tag"] == ""
    assert r.json()["reply"]["tagged_at"] is None
    assert db.is_suppressed("founder@glowco.in")
    assert store.get_lead(sent["lead_id"])["status"] == "unsubscribed"


def test_unknown_tag_rejected_422(env, client):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    _reply("<r1@glowco.in>", sent)
    r = client.post("/api/outreach/replies/tag", json={"id": "<r1@glowco.in>", "tag": "spam"})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "unknown_tag"
    assert db.list_reply_inbox()[0]["tag"] == ""
    with pytest.raises(ValueError):
        db.set_reply_tag("<r1@glowco.in>", "HOT!")


def test_tagging_an_unknown_or_non_genuine_reply_is_404(env, client):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    _reply("<ooo@glowco.in>", sent, auto=True)
    assert client.post("/api/outreach/replies/tag", json={"id": "<nope@x>", "tag": "hot"}).status_code == 404
    r = client.post("/api/outreach/replies/tag", json={"id": "<ooo@glowco.in>", "tag": "unsubscribe"})
    assert r.status_code == 404
    assert not db.is_suppressed("founder@glowco.in")


def test_unread_count_drops_after_seen(env, client):
    a = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    _reply("<r1@x>", a)
    _reply("<r2@x>", a)
    _reply("<ooo@x>", a, auto=True)
    assert client.get("/api/outreach/replies/unread-count").json() == {"unread": 2}
    r = client.post("/api/outreach/replies/seen", json={"ids": ["<r1@x>", "<unknown@x>"]})
    assert r.status_code == 200 and r.json()["marked"] == 1
    assert client.get("/api/outreach/replies/unread-count").json() == {"unread": 1}
    # Marking it again changes nothing (seen_at keeps the first time).
    assert client.post("/api/outreach/replies/seen", json={"ids": ["<r1@x>"]}).json()["marked"] == 0


def test_reply_routes_need_the_api_key(env):
    from fastapi.testclient import TestClient
    import app as app_module

    anon = TestClient(app_module.app, raise_server_exceptions=False)
    assert anon.get("/api/outreach/replies").status_code == 401
    assert anon.get("/api/outreach/replies/unread-count").status_code == 401
    assert anon.post("/api/outreach/replies/tag", json={"id": "x", "tag": "hot"}).status_code == 401
    assert anon.get("/api/outreach/analytics/weekly").status_code == 401


# ---------------------------------------------------------------- weekly analytics

def _week(rows, start):
    return next(r for r in rows if r["week_start_ist"] == start)


def test_weekly_table_cohorts_replies_to_day1_week(env):
    # Sun 15 Nov 23:30 IST: still the week of Mon 9 Nov.
    late_sunday = _day1("Glow Co", "founder@glowco.in", "2026-11-15 18:00:00")
    # Mon 16 Nov 00:30 IST: the week of Mon 16 Nov.
    early_monday = _day1("Bloom", "hello@bloom.in", "2026-11-15 19:00:00")
    _reply("<r1@x>", late_sunday)
    _set_timestamp("email_replies", "<r1@x>", "2026-11-17 05:00:00", key="reply_message_id")
    rows = analytics.weekly_table(weeks=4, now=NOW)
    assert [r["week_start_ist"] for r in rows] == ["2026-11-23", "2026-11-16", "2026-11-09", "2026-11-02"]
    week_a, week_b = _week(rows, "2026-11-09"), _week(rows, "2026-11-16")
    assert (week_a["sent"], week_a["replies"], week_a["reply_rate"]) == (1, 1, 1.0)
    assert (week_b["sent"], week_b["replies"], week_b["reply_rate"]) == (1, 0, 0.0)
    assert _week(rows, "2026-11-23") == {
        "week_start_ist": "2026-11-23", "sent": 0, "opened": None, "open_rate": None, "replies": 0,
        "positive_replies": 0, "meetings_booked": 0, "reply_rate": None,
    }


def test_weekly_table_attributes_a_reply_to_the_day4_to_its_day1(env):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    d4 = db.log_email("Glow Co", "glowco.in", sent["email"], FROM, "Re: Hi", "Body", message_id="<d4@x>",
                      variant="outreach-d4", followup_of=sent["history_id"])
    _set_timestamp("email_history", d4, "2026-11-23 04:30:00")
    db.log_reply("<r1@x>", "<d4@x>", sent["email"], sent["email"], "Re: Hi")
    rows = analytics.weekly_table(weeks=2, now=NOW)
    assert _week(rows, "2026-11-16")["replies"] == 1 and _week(rows, "2026-11-16")["sent"] == 1
    assert _week(rows, "2026-11-23")["sent"] == 0


def test_positive_and_meetings_counts(env):
    leads = [_day1(f"Brand {i}", f"b{i}@brand{i}.in", "2026-11-16 04:30:00") for i in range(6)]
    _reply("<hot@x>", leads[0], tag="hot")
    _reply("<fu@x>", leads[1], tag="follow_up")
    _reply("<mb@x>", leads[2], tag="meeting_booked")
    _reply("<nn@x>", leads[3], tag="not_now")
    _reply("<un@x>", leads[4])
    # Two replies from one lead count once.
    _reply("<mb2@x>", leads[2], tag="hot")
    _reply("<ooo@x>", leads[5], auto=True, tag=None)
    tuesday = datetime(2026, 11, 17, 6, 30, tzinfo=timezone.utc)
    week = _week(analytics.weekly_table(weeks=1, now=tuesday), "2026-11-16")
    assert week["sent"] == 6
    assert week["replies"] == 5
    assert week["positive_replies"] == 3
    assert week["meetings_booked"] == 1
    assert week["reply_rate"] == round(5 / 6, 4)


def test_open_rate_none_when_tracking_off(env, monkeypatch):
    sent = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    db.log_email_open(tracking_id_for(sent["message_id"]), "Mozilla/5.0", "h")
    week = _week(analytics.weekly_table(weeks=2, now=NOW), "2026-11-16")
    assert week["open_rate"] is None and week["opened"] is None

    monkeypatch.setattr(config, "EMAIL_OPEN_TRACKING", True, raising=False)
    monkeypatch.setattr(config, "APP_BASE_URL", "https://app.example", raising=False)
    _day1("Bloom", "hello@bloom.in", "2026-11-16 04:30:00")
    other = _day1("Fern", "hi@fern.in", "2026-11-16 04:30:00")
    db.log_email_open(tracking_id_for(other["message_id"]), "curl/8", "h", is_automated=True)
    week = _week(analytics.weekly_table(weeks=2, now=NOW), "2026-11-16")
    assert week["opened"] == 1 and week["open_rate"] == round(1 / 3, 4)


def test_weekly_table_only_counts_outreach_variants(env):
    outreach = _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00", variant="outreach-d1-intl")
    legacy = _day1("Acme Clinic", "info@acmeclinic.in", "2026-11-16 04:30:00", variant="ai-v1", lead=False)
    social = _day1("Fern", "hi@fern.in", "2026-11-16 04:30:00", variant="social-email", lead=False)
    d4 = db.log_email("Glow Co", "glowco.in", outreach["email"], FROM, "Re: Hi", "Body", message_id="<d4@x>",
                      variant="outreach-d4", followup_of=outreach["history_id"])
    _set_timestamp("email_history", d4, "2026-11-19 04:30:00")
    _reply("<r-legacy@x>", legacy, lead=False, tag="meeting_booked")
    _reply("<r-social@x>", social, lead=False, tag="hot")
    week = _week(analytics.weekly_table(weeks=2, now=NOW), "2026-11-16")
    assert week["sent"] == 1
    assert week["replies"] == 0 and week["positive_replies"] == 0 and week["meetings_booked"] == 0


def test_weekly_route(env, client):
    _day1("Glow Co", "founder@glowco.in", "2026-11-16 04:30:00")
    r = client.get("/api/outreach/analytics/weekly?weeks=3")
    assert r.status_code == 200
    body = r.json()
    assert len(body["weeks"]) == 3 and body["open_tracking"] is False
    assert client.get("/api/outreach/analytics/weekly?weeks=0").status_code == 422
