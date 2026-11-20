"""The prep lock (final review item 1a): while the weekly prep job runs, no
HTTP route that sends, starts sending or changes sending, cap or delivery
state works for ANY key (423 prep_running). Only the prep key sets or clears
it; it expires on its own. In-process jobs are not blocked."""
import importlib.util
import inspect
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as app_module
import config
from emailer import prep_lock
from import_test_support import client_with_key, make_outreach_ready, use_temp_db
from storage import db

ROOT = Path(__file__).parent
PREP = "prep-" + "p" * 24

# Every route the lock must refuse, with a body that would otherwise be valid.
LOCKED_ROUTES = [
    ("/api/sending/pause", {"paused": False}),
    ("/api/sending/weekly-cap", {"cap": 40}),
    ("/api/outreach/batches", {"lead_ids": [1]}),
    ("/api/outreach/followups/run", None),
    ("/api/outreach/leads/1/retry", {}),
    ("/api/outreach/leads/1/resolve-delivery", {"outcome": "sent"}),
    ("/api/outreach/replies/tag", {"id": "<r@x>", "tag": ""}),
    ("/api/outreach/archive-off-target", {"dry_run": False, "items": []}),
    ("/api/send", {"email": "a@b.com", "subject": "S", "body": "B"}),
    ("/api/send-followup", {"history_id": 1, "subject": "S", "body": "B"}),
    ("/api/social/send", {"company": "C", "target": "a@b.com", "subject": "S", "body": "B"}),
]


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    make_outreach_ready(monkeypatch, "kshitij@outreach-mmga.example")
    monkeypatch.setattr(config, "OUTREACH_PREP_API_KEY", PREP)
    monkeypatch.setattr(config, "OUTREACH_PREP_LOCK_HOURS", 10, raising=False)
    main = client_with_key(monkeypatch)
    prep = TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Key": PREP})
    return main, prep


def test_only_the_prep_key_sets_or_clears_the_lock(env):
    main, prep = env
    for on in (True, False):
        r = main.post("/api/outreach/prep-lock", json={"on": on})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "prep_key_only"
    assert prep_lock.is_on() is False
    r = prep.post("/api/outreach/prep-lock", json={"on": True})
    assert r.status_code == 200 and r.json()["on"] is True
    assert prep_lock.is_on() is True
    # the main key cannot clear it either
    assert main.post("/api/outreach/prep-lock", json={"on": False}).status_code == 403
    assert prep_lock.is_on() is True
    r = prep.post("/api/outreach/prep-lock", json={"on": False})
    assert r.status_code == 200 and r.json()["on"] is False
    assert prep.post("/api/outreach/prep-lock", json={"on": "yes"}).status_code == 422


def test_lock_on_refuses_every_listed_route_for_any_key(env):
    main, prep = env
    assert prep.post("/api/outreach/prep-lock", json={"on": True}).status_code == 200
    for path, body in LOCKED_ROUTES:
        r = main.post(path, json=body) if body is not None else main.post(path)
        assert r.status_code == 423, (path, r.status_code, r.text)
        detail = r.json()["detail"]
        assert detail["code"] == "prep_running", path
        assert "Weekly prep running, sending controls locked until" in detail["message"]
        assert "IST" in detail["message"] and detail["until_ist"]
        # and the prep key still gets its own 403 (it never reaches these)
        assert prep.post(path, json=body).status_code == 403, path


def test_pausing_still_works_while_locked(env):
    main, prep = env
    db.set_setting("sending_paused", "0")
    prep.post("/api/outreach/prep-lock", json={"on": True})
    r = main.post("/api/sending/pause", json={"paused": True})
    assert r.status_code == 200 and db.get_setting("sending_paused") == "1"
    # read only routes keep working, the archive preview too
    assert main.get("/api/sending/status").status_code == 200
    assert main.post("/api/outreach/archive-off-target", json={"dry_run": True}).status_code == 200
    assert main.post("/api/outreach/batches/cancel").status_code == 200


def test_unsubscribe_tag_is_never_blocked_by_the_lock(env):
    """An opt out only stops sending, so the owner can always record it."""
    main, prep = env
    prep.post("/api/outreach/prep-lock", json={"on": True})
    r = main.post("/api/outreach/replies/tag", json={"id": "<nope@x>", "tag": "unsubscribe"})
    assert r.status_code != 423, r.text  # reaches the handler (404: no such reply)
    r = main.post("/api/outreach/replies/tag", json={"id": "<nope@x>", "tag": "hot"})
    assert r.status_code == 423 and r.json()["detail"]["code"] == "prep_running"


def test_status_reports_the_lock(env):
    main, prep = env
    assert main.get("/api/sending/status").json()["prep_lock"]["on"] is False
    prep.post("/api/outreach/prep-lock", json={"on": True})
    lock = main.get("/api/sending/status").json()["prep_lock"]
    assert lock["on"] is True and len(lock["until_hhmm_ist"]) == 5
    until = datetime.fromisoformat(lock["until_ist"])
    assert timedelta(hours=9, minutes=59) < until - datetime.now(timezone.utc) <= timedelta(hours=10)


def test_lock_off_or_expired_is_normal(env, monkeypatch):
    main, prep = env
    prep.post("/api/outreach/prep-lock", json={"on": True})
    prep.post("/api/outreach/prep-lock", json={"on": False})
    r = main.post("/api/sending/weekly-cap", json={"cap": 40})
    assert r.status_code == 200, r.text
    # a crashed launcher never cleared it: it expires on its own
    db.set_setting(prep_lock.LOCK_KEY, (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"))
    assert prep_lock.is_on() is False
    assert main.post("/api/sending/weekly-cap", json={"cap": 41}).status_code == 200
    db.set_setting(prep_lock.LOCK_KEY, (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"))
    assert main.post("/api/sending/weekly-cap", json={"cap": 42}).status_code == 423


def test_lock_never_lasts_longer_than_the_limit(env, monkeypatch):
    _, prep = env
    # a stored expiry far in the future (clock trouble, a hand edit) is capped
    db.set_setting(prep_lock.LOCK_KEY, "2099-01-01 00:00:00")
    state = prep_lock.state()
    assert state["on"] is True
    assert datetime.fromisoformat(state["until_ist"]) - datetime.now(timezone.utc) <= timedelta(hours=10, minutes=1)


def test_unreadable_lock_fails_closed(monkeypatch):
    monkeypatch.setattr(prep_lock.db, "get_setting", lambda k: (_ for _ in ()).throw(RuntimeError("db gone")))
    assert prep_lock.is_on() is True


def test_one_helper_guards_every_route():
    src = inspect.getsource(app_module)
    assert src.count("Depends(refuse_while_prep_locked)") >= 8
    for name in ("sending_pause", "archive_off_target", "tag_outreach_reply"):
        assert "to_thread(_refuse_if_prep_locked)" in inspect.getsource(getattr(app_module, name))


def test_in_process_jobs_ignore_the_lock():
    from emailer import send_guard
    from outreach import runner, sequence
    for mod in (sequence, runner, send_guard):
        assert "prep_lock" not in inspect.getsource(mod)


def test_prep_key_route_table_has_the_lock_route():
    assert app_module._prep_key_allows("POST", "/api/outreach/prep-lock")
    assert len(app_module.PREP_KEY_ROUTES) == 8


def test_banner_and_outreach_tab_show_the_lock():
    banner = (ROOT / "frontend" / "src" / "SendingBanner.jsx").read_text(encoding="utf-8")
    assert "Weekly prep running, sending controls locked until" in banner and "prep_lock" in banner
    view = (ROOT / "frontend" / "src" / "OutreachView.jsx").read_text(encoding="utf-8")
    assert "prepLocked" in view and "sending controls locked until" in view


def test_the_prep_client_has_no_prep_lock_command():
    spec = importlib.util.spec_from_file_location("outreach_prep_client", ROOT / "deploy" / "outreach_prep_client.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    assert all("prep-lock" not in path for _, path in client.ROUTES.values())
    assert "prep-lock" not in (ROOT / "deploy" / "outreach_prep_client.py").read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        client._parser().parse_args(["prep-lock"])
