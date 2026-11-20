"""Task 11 carry-over: the owner resolves a check_delivery lead (a send that
may or may not have been delivered) after looking at History and the
outreach mailbox's Sent folder.

- "sent": day 1 -> sent_1 with the touch1 fields from the History row (one is
  written when none exists, so the caps and "never twice" see it) and the
  follow-up schedule counted from the real send time; day 4 -> inactive.
- "not_sent": only with the typed confirmation text. Day 1 -> failed with
  reached_transport cleared and the touch1 fields cleared, the History row
  marked confirmed_not_sent (no longer counts as "already emailed"), so a
  retry is possible. Day 4 -> failed (a lead with a day 1 is never resent).
"""
import sqlite3
from datetime import datetime, timezone

import pytest

import app as app_module
from emailer.smtp_sender import DeliveryUnknownError
from import_test_support import client_with_key
from outreach import runner, sequence, store
from storage import db
from test_outreach_runner import (  # noqa: F401  (fixtures)
    FROM, RecordingSender, _force_status, _history, _queued, _run, _today, env, unpaused,
)


def _set_history(history_id, **fields):
    conn = sqlite3.connect(db.DB_PATH)
    try:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE email_history SET {sets} WHERE id = ?", [*fields.values(), history_id])
        conn.commit()
    finally:
        conn.close()


async def _unknown_day1(env):
    ids = await _queued(1)
    await _run(ids, RecordingSender(fail=DeliveryUnknownError("Delivery unknown: the connection dropped")))
    lead = store.get_lead(ids[0])
    assert lead["status"] == "check_delivery"
    return lead


# ---------------------------------------------------------------- day 1

async def test_sent_moves_a_day1_check_to_sent_1_with_the_history_row(env):
    lead = await _unknown_day1(env)
    [row] = _history()
    _set_history(row["id"], timestamp="2026-11-16 05:00:00")  # Monday 10:30 IST
    out = runner.resolve_delivery(lead["id"], "sent")
    assert out["status"] == "sent_1"
    assert out["touch1_history_id"] == row["id"] and out["touch1_message_id"] == row["message_id"]
    assert out["touch1_sent_at"] == "2026-11-16 05:00:00"
    # the follow-up schedule is the one the real send would have had
    assert out["touch2_due_at"] == runner.touch2_due_at(datetime(2026, 11, 16, 5, 0, tzinfo=timezone.utc))
    assert out["reached_transport"] is False and out["last_error"] is None
    assert _history()[0]["delivery_status"] == "confirmed_sent"
    assert len(_history()) == 1, "no second History row for the same send"


async def test_sent_without_a_history_row_writes_one(env, monkeypatch):
    ids = await _queued(1)
    real = db.log_email

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "log_email", broken)
    sender = RecordingSender()
    assert runner._send_one(ids[0], 1, sender) == "stopped:history_failed"
    monkeypatch.setattr(db, "log_email", real)
    assert _history() == []
    lead = store.get_lead(ids[0])
    out = runner.resolve_delivery(lead["id"], "sent")
    [row] = _history()
    assert row["target_email"] == lead["email"] and row["message_id"] == sender.sent[0]["message_id"]
    assert row["variant"] == "outreach-d1-india" and row["sender_email"] == FROM
    assert row["subject"] == lead["subject_1"] and row["body"] == lead["body_1"]
    assert out["status"] == "sent_1" and out["touch1_history_id"] == row["id"]
    assert out["touch1_sent_at"] == lead["touch1_sent_at"]
    assert db.has_been_emailed(lead["email"]), "the caps and 'never twice' now see the send"


async def test_not_sent_needs_the_typed_confirmation(env):
    lead = await _unknown_day1(env)
    for text in (None, "", "yes", "not"):
        with pytest.raises(runner.service.FlowError) as raised:
            runner.resolve_delivery(lead["id"], "not_sent", confirm_text=text)
        assert raised.value.status_code == 409
        assert raised.value.detail["code"] == "confirmation_required"
    assert store.get_lead(lead["id"])["status"] == "check_delivery"


async def test_not_sent_with_confirmation_fails_the_lead_and_allows_a_retry(env):
    lead = await _unknown_day1(env)
    [row] = _history()
    out = runner.resolve_delivery(lead["id"], "not_sent", confirm_text="  not sent ")
    assert out["status"] == "failed" and out["reached_transport"] is False
    assert out["touch1_history_id"] is None and out["touch1_message_id"] is None
    assert "not sent" in out["last_error"].lower()
    assert _history()[0]["delivery_status"] == "confirmed_not_sent"
    assert not db.has_been_emailed(lead["email"]), "a send the owner confirmed did not happen is not 'emailed'"
    # still counted by the caps (conservative)
    assert db.count_emails_sent_since("2000-01-01 00:00:00") == 1
    requeued = await runner.retry_failed(lead["id"], _today())
    assert requeued["status"] == "queued"
    assert row["id"]


# ---------------------------------------------------------------- day 4

async def _day4_check(env):
    lead = await _unknown_day1(env)
    runner.resolve_delivery(lead["id"], "sent")
    lead = store.get_lead(lead["id"])
    history_id = db.log_email(lead["company"], "", lead["email"], FROM, "Re: x", "body", message_id="<d4@x>",
                              variant="outreach-d4", followup_of=lead["touch1_history_id"],
                              delivery_status="unknown")
    _force_status(lead["id"], status="check_delivery", touch2_history_id=history_id)
    return store.get_lead(lead["id"]), history_id


async def test_sent_on_a_day4_check_ends_the_sequence(env):
    lead, history_id = await _day4_check(env)
    out = runner.resolve_delivery(lead["id"], "sent")
    assert out["status"] == "inactive" and out["inactive_reason"] == sequence.INACTIVE_DONE
    assert out["touch2_history_id"] == history_id and out["touch2_sent_at"]
    assert out["touch1_history_id"] == lead["touch1_history_id"]


async def test_not_sent_on_a_day4_check_ends_the_sequence_inactive_and_keeps_day1(env):
    lead, history_id = await _day4_check(env)
    out = runner.resolve_delivery(lead["id"], "not_sent", confirm_text="NOT SENT")
    # a lead with a day 1 is never emailed again: the sequence ends, no retry
    assert out["status"] == "inactive" and out["reached_transport"] is False
    assert "not sent" in out["inactive_reason"].lower()
    assert out["touch1_history_id"] == lead["touch1_history_id"]
    rows = {r["id"]: r for r in _history()}
    assert rows[history_id]["delivery_status"] == "confirmed_not_sent"
    assert rows[lead["touch1_history_id"]]["delivery_status"] == "confirmed_sent"
    assert db.has_been_emailed(lead["email"]), "day 1 still went"


# ---------------------------------------------------------------- review fixes (round 1)

async def test_not_sent_is_refused_when_the_server_accepted_day1(env, monkeypatch):
    ids = await _queued(1)
    real = db.log_email

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "log_email", broken)
    sender = RecordingSender()
    assert runner._send_one(ids[0], 1, sender) == "stopped:history_failed"
    monkeypatch.setattr(db, "log_email", real)
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(ids[0], "not_sent", confirm_text="NOT SENT")
    assert raised.value.status_code == 409 and raised.value.detail["code"] == "known_sent"
    msg = raised.value.detail["message"]
    assert "accepted" in msg and sender.sent[0]["message_id"] in msg and "cannot be marked as not sent" in msg
    assert store.get_lead(ids[0])["status"] == "check_delivery"


async def test_not_sent_is_refused_when_history_shows_a_normal_day1_send(env):
    lead = await _unknown_day1(env)
    [row] = _history()
    _set_history(row["id"], delivery_status=None)  # an accepted send
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(lead["id"], "not_sent", confirm_text="NOT SENT")
    assert raised.value.detail["code"] == "known_sent"


async def test_not_sent_is_refused_when_the_day4_was_accepted(env):
    lead, history_id = await _day4_check(env)
    _set_history(history_id, delivery_status=None)
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(lead["id"], "not_sent", confirm_text="NOT SENT")
    assert raised.value.detail["code"] == "known_sent"
    _force_status(lead["id"], touch2_sent_at="2026-11-18 05:00:00")
    _set_history(history_id, delivery_status="unknown")
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(lead["id"], "not_sent", confirm_text="NOT SENT")
    assert raised.value.detail["code"] == "known_sent"


async def test_sent_reuses_the_latest_day1_row_for_the_address(env):
    lead = await _unknown_day1(env)
    [row] = _history()
    _force_status(lead["id"], touch1_history_id=None, touch1_message_id=None)
    out = runner.resolve_delivery(lead["id"], "sent")
    assert len(_history()) == 1, "the existing day 1 row is reused, not a second one written"
    assert out["touch1_history_id"] == row["id"] and out["touch1_message_id"] == row["message_id"]


async def test_two_sent_resolutions_write_at_most_one_history_row(env, monkeypatch):
    ids = await _queued(1)
    real = db.log_email

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(db, "log_email", broken)
    assert runner._send_one(ids[0], 1, RecordingSender()) == "stopped:history_failed"
    monkeypatch.setattr(db, "log_email", real)
    stale = store.get_lead(ids[0])
    runner.resolve_delivery(ids[0], "sent")
    # a second request that read the lead before the first one finished
    monkeypatch.setattr(runner.service, "_load", lambda lead_id: dict(stale))
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(ids[0], "sent")
    assert raised.value.detail["code"] == "lead_changed"
    assert len(_history()) == 1


def test_meta_says_whether_the_followup_attaches_the_pdf(env, monkeypatch):
    from outreach import service
    monkeypatch.setattr(service.config, "OUTREACH_FOLLOWUP_ATTACH_PDF", False, raising=False)
    assert service.meta()["followup_attach_pdf"] is False
    monkeypatch.setattr(service.config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True, raising=False)
    assert service.meta()["followup_attach_pdf"] is True
    from outreach import copy as outreach_copy
    assert service.meta()["day4_pdf_line"] == outreach_copy.DAY4_PDF_LINE


# ---------------------------------------------------------------- refusals

async def test_only_a_check_delivery_lead_can_be_resolved(env):
    ids = await _queued(1)
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(ids[0], "sent")
    assert raised.value.status_code == 409 and raised.value.detail["code"] == "not_check_delivery"
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(ids[0], "maybe")
    assert raised.value.status_code == 422 and raised.value.detail["code"] == "invalid_outcome"
    with pytest.raises(runner.service.FlowError) as raised:
        runner.resolve_delivery(999, "sent")
    assert raised.value.status_code == 404


def test_has_been_emailed_ignores_only_confirmed_not_sent_rows(env):
    db.log_email("A", "", "a@x.example", FROM, "s", "b", delivery_status="unknown")
    assert db.has_been_emailed("a@x.example")
    db.log_email("B", "", "b@x.example", FROM, "s", "b", delivery_status="confirmed_not_sent")
    assert not db.has_been_emailed("b@x.example")
    db.log_email("C", "", "c@x.example", FROM, "s", "b", delivery_status="confirmed_sent")
    assert db.has_been_emailed("c@x.example")


# ---------------------------------------------------------------- route

async def test_resolve_route(env, monkeypatch):
    lead = await _unknown_day1(env)
    monkeypatch.setattr(app_module, "ses", RecordingSender())
    client = client_with_key(monkeypatch)
    url = f"/api/outreach/leads/{lead['id']}/resolve-delivery"
    r = client.post(url, json={"outcome": "not_sent"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "confirmation_required"
    assert "message" in r.json()["detail"]
    assert client.post(url, json={"outcome": "lost"}).status_code == 422
    r = client.post(url, json={"outcome": "sent"})
    assert r.status_code == 200, r.text
    assert r.json()["lead"]["status"] == "sent_1"
    r = client.post(url, json={"outcome": "sent"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_check_delivery"


def test_resolve_route_requires_api_key_and_is_above_the_static_mount(env, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_module.config, "API_KEY", "secret-key")
    client = TestClient(app_module.app, raise_server_exceptions=False)
    r = client.post("/api/outreach/leads/1/resolve-delivery", json={"outcome": "sent"})
    assert r.status_code in (401, 403)
    paths = [getattr(r, "path", "") for r in app_module.app.routes]
    mount = next((i for i, r in enumerate(app_module.app.routes) if getattr(r, "path", None) == ""), len(paths))
    assert paths.index("/api/outreach/leads/{lead_id}/resolve-delivery") < mount


def test_resolve_route_is_rate_limited(env, monkeypatch):
    client = client_with_key(monkeypatch)
    codes = [client.post("/api/outreach/leads/999/resolve-delivery", json={"outcome": "sent"}).status_code
             for _ in range(12)]
    assert codes[0] == 404 and 429 in codes


# ---------------------------------------------------------------- import list: archived filter

def test_import_leads_route_can_include_archived(env, monkeypatch):
    from import_test_support import make_row
    from storage import import_store
    batch_id = import_store.create_batch("a.csv", [
        {**make_row(email="a@acme.com"), "status": "ready"},
        {**make_row(email="b@beta.com", organization="Beta Agro"), "status": "ready"},
    ])
    page = import_store.list_leads(batch_id)
    archived_id = next(lead["id"] for lead in page["leads"] if lead["email"] == "b@beta.com")
    import_store.archive_lead(archived_id, "agriculture")
    client = client_with_key(monkeypatch)
    r = client.get(f"/api/import/batches/{batch_id}/leads")
    assert [lead["email"] for lead in r.json()["leads"]] == ["a@acme.com"]
    r = client.get(f"/api/import/batches/{batch_id}/leads", params={"include_archived": "true"})
    emails = {lead["email"]: lead for lead in r.json()["leads"]}
    assert set(emails) == {"a@acme.com", "b@beta.com"}
    assert emails["b@beta.com"]["archived_reason"] == "agriculture"
