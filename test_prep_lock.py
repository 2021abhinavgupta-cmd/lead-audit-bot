"""The prep lock (final review item 1a): while the weekly prep job runs, no
HTTP route that sends, starts sending or changes sending, cap or delivery
state works for ANY key (423 prep_running). Only the prep key sets or clears
it; it expires on its own. In-process jobs are not blocked."""
import importlib.util
import inspect
import uuid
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
    # an archived sent_1 lead coming back would be picked up by the in-app follow-up job
    ("/api/outreach/leads/1/unarchive", None),
    ("/api/send", {"email": "a@b.com", "subject": "S", "body": "B"}),
    ("/api/send-followup", {"history_id": 1, "subject": "S", "body": "B"}),
    ("/api/social/send", {"company": "C", "target": "a@b.com", "subject": "S", "body": "B"}),
]


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    make_outreach_ready(monkeypatch, "kshitij@outreach-mmga.example")
    # a key per test: the prep-lock route's rate limit is per key
    key = f"prep-{uuid.uuid4().hex}"
    monkeypatch.setattr(config, "OUTREACH_PREP_API_KEY", key)
    monkeypatch.setattr(config, "OUTREACH_PREP_LOCK_HOURS", 10, raising=False)
    main = client_with_key(monkeypatch)
    prep = TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Key": key})
    return main, prep


def _lock_on(prep) -> str:
    r = prep.post("/api/outreach/prep-lock", json={"on": True})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _lock_off(prep, token):
    return prep.post("/api/outreach/prep-lock", json={"on": False, "token": token})


def test_only_the_prep_key_sets_or_clears_the_lock(env):
    main, prep = env
    for on in (True, False):
        r = main.post("/api/outreach/prep-lock", json={"on": on})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "prep_key_only"
    assert prep_lock.is_on() is False
    r = prep.post("/api/outreach/prep-lock", json={"on": True})
    assert r.status_code == 200 and r.json()["on"] is True
    token = r.json()["token"]
    assert prep_lock.is_on() is True
    # the main key cannot clear it either, even with the token
    assert main.post("/api/outreach/prep-lock", json={"on": False, "token": token}).status_code == 403
    assert prep_lock.is_on() is True
    r = _lock_off(prep, token)
    assert r.status_code == 200 and r.json()["on"] is False and "token" not in r.json()
    assert prep.post("/api/outreach/prep-lock", json={"on": "yes"}).status_code == 422


def test_clearing_needs_the_one_time_token(env):
    """The prep key alone (readable by a run that got at it) cannot clear the
    lock early: only the launcher holds the token."""
    _, prep = env
    token = _lock_on(prep)
    assert len(token) >= 40
    for body in ({"on": False}, {"on": False, "token": ""}, {"on": False, "token": "x" * 43},
                 {"on": False, "token": token[:-1]}):
        r = prep.post("/api/outreach/prep-lock", json=body)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "prep_lock_token", body
        assert prep_lock.is_on() is True
    # only the hash is stored
    stored = db.get_setting(prep_lock.TOKEN_KEY)
    assert token not in (stored or "") and len(stored) == 64
    # turning it on again while it is on does not hand out a new token
    r = prep.post("/api/outreach/prep-lock", json={"on": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "prep_lock_active"
    assert "token" not in r.text.replace("prep_lock_token", "")
    assert _lock_off(prep, token).status_code == 200 and prep_lock.is_on() is False
    # a used token is spent: the next lock has a new one
    assert _lock_on(prep) != token


def test_expiry_clears_the_lock_and_its_token(env):
    _, prep = env
    _lock_on(prep)
    db.set_setting(prep_lock.LOCK_KEY, (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"))
    assert prep_lock.is_on() is False
    # clearing an expired lock needs no token, and a new run can take it again
    assert prep.post("/api/outreach/prep-lock", json={"on": False}).status_code == 200
    assert _lock_on(prep)


def test_lock_on_refuses_every_listed_route_for_any_key(env):
    main, prep = env
    _lock_on(prep)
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
    _lock_off(prep, _lock_on(prep))
    r = main.post("/api/sending/weekly-cap", json={"cap": 40})
    assert r.status_code == 200, r.text
    # a crashed launcher never cleared it: it expires on its own
    db.set_setting(prep_lock.LOCK_KEY, (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"))
    assert prep_lock.is_on() is False
    assert main.post("/api/sending/weekly-cap", json={"cap": 41}).status_code == 200
    db.set_setting(prep_lock.LOCK_KEY, (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"))
    assert main.post("/api/sending/weekly-cap", json={"cap": 42}).status_code == 423


@pytest.mark.parametrize("stored", ["2099-01-01 00:00:00", "not a time"])
def test_lock_never_lasts_longer_than_the_limit(env, stored):
    # a stored expiry far in the future (clock trouble, a hand edit) or an
    # unreadable one is rewritten to now + the limit, so it truly expires
    db.set_setting(prep_lock.LOCK_KEY, stored)
    state = prep_lock.state()
    assert state["on"] is True
    rewritten = datetime.strptime(db.get_setting(prep_lock.LOCK_KEY), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    assert timedelta(hours=9, minutes=59) < rewritten - datetime.now(timezone.utc) <= timedelta(hours=10)
    assert datetime.fromisoformat(state["until_ist"]) == rewritten
    # and it stays put on the next read (no sliding expiry)
    prep_lock.is_on()
    assert db.get_setting(prep_lock.LOCK_KEY) == rewritten.strftime("%Y-%m-%d %H:%M:%S")


def test_unreadable_lock_fails_closed(monkeypatch):
    monkeypatch.setattr(prep_lock.db, "get_setting", lambda k: (_ for _ in ()).throw(RuntimeError("db gone")))
    assert prep_lock.is_on() is True


def test_one_helper_guards_every_route():
    src = inspect.getsource(app_module)
    assert src.count("Depends(refuse_while_prep_locked)") >= 9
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
    guide = (ROOT / "frontend" / "src" / "OutreachGuide.jsx").read_text(encoding="utf-8")
    assert "prepLocked" in view and "sending is locked until" in guide and "prepLocked" in guide
    assert "!prepLocked" in view, "canSendBatch stays false while the prep lock is on"


def test_the_prep_client_has_no_prep_lock_command():
    spec = importlib.util.spec_from_file_location("outreach_prep_client", ROOT / "deploy" / "outreach_prep_client.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    assert all("prep-lock" not in path for _, path in client.ROUTES.values())
    assert "prep-lock" not in (ROOT / "deploy" / "outreach_prep_client.py").read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        client._parser().parse_args(["prep-lock"])


def test_unarchive_is_locked_but_archive_is_not(env):
    from outreach import store
    main, prep = env
    lead = store.create_lead({"company": "Glow", "email": "a@glow.in", "instagram_handle": "glow",
                              "industry": "d2c_ecommerce", "geography": "india", "status": "sent_1",
                              "touch1_sent_at": "2026-11-16 04:30:00", "touch2_due_at": "2026-11-19 04:30:00"})
    _lock_on(prep)
    r = main.post(f"/api/outreach/leads/{lead}/archive", json={"reason": "it_services"})
    assert r.status_code == 200, r.text   # archiving only stops sending
    r = main.post(f"/api/outreach/leads/{lead}/unarchive")
    assert r.status_code == 423 and r.json()["detail"]["code"] == "prep_running"
    assert store.get_lead(lead)["archived_at"]


def test_scripts_keep_the_token_out_of_claude_env_logs_and_disk():
    ps1 = (ROOT / "deploy" / "weekly-outreach-prep.ps1").read_text(encoding="utf-8")
    sh = (ROOT / "deploy" / "weekly-outreach-prep.sh").read_text(encoding="utf-8")
    # PowerShell: a script variable only (never $env:), passed as an argument
    assert "$lockToken" in ps1 and "$env:" not in ps1.split("$lockToken", 1)[1].split("lock off", 1)[0]
    assert not any("$env:" in l and "oken" in l for l in ps1.splitlines())
    assert 'lock off "--token=$lockToken"' in ps1
    assert "PREP_LOCK_TOKEN=" in ps1 and '-notlike "PREP_LOCK_TOKEN=*"' in ps1
    # sh: never exported, unset first so an inherited variable cannot carry it
    assert "unset LOCK_TOKEN" in sh and "export LOCK_TOKEN" not in sh
    assert not any(l.strip().startswith("export") for l in sh.splitlines())
    assert 'lock off --token="$LOCK_TOKEN"' in sh and "grep -v '^PREP_LOCK_TOKEN='" in sh
    for text in (ps1, sh):
        claude_line = next(l for l in text.splitlines() if "claude -p" in l and not l.lstrip().startswith("#"))
        assert "oken" not in claude_line
        assert "Out-File" not in text and "Set-Content" not in text


def test_launcher_prints_the_token_on_its_own_line_only(monkeypatch, capsys):
    import io
    import json
    spec = importlib.util.spec_from_file_location("prep_launcher", ROOT / "deploy" / "prep_launcher.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    sent = {}

    class _Resp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(req, timeout=None):
        sent.update(json.loads(req.data))
        body = {"on": sent["on"]}
        if sent["on"]:
            body["token"] = "T0KEN-abc"
        return _Resp(json.dumps(body).encode())

    monkeypatch.setattr(launcher._OPENER, "open", fake_open)
    env = {"LEAD_AUDIT_API_URL": "http://localhost:8000", "LEAD_AUDIT_API_KEY": "prep"}
    assert launcher.set_lock(True, env) == 0
    out = capsys.readouterr().out.splitlines()
    assert [l for l in out if "T0KEN-abc" in l] == ["PREP_LOCK_TOKEN=T0KEN-abc"]
    assert launcher.set_lock(False, env, token="T0KEN-abc") == 0
    assert sent == {"on": False, "token": "T0KEN-abc"}
    assert "T0KEN-abc" not in capsys.readouterr().out


def test_scripts_deny_reading_secrets():
    ps1 = (ROOT / "deploy" / "weekly-outreach-prep.ps1").read_text(encoding="utf-8")
    sh = (ROOT / "deploy" / "weekly-outreach-prep.sh").read_text(encoding="utf-8")
    for text in (ps1, sh):
        assert "--disallowedTools" in text
        for rule in ('"Grep"', '"Glob"', '"Read(./.env)"', '"Read(./.env.*)"', '"Read(**/.env)"',
                     '"Read(**/.env.*)"', '"Read(./data/*.db*)"', '"Read(./data/*.sqlite*)"',
                     '"Bash(grep *)"', '"Bash(find *)"', '"Bash(git *)"'):
            assert rule in text, rule


def test_launcher_parses_any_token_and_tokens_never_start_with_a_dash():
    """argparse reads "--token -abc" as an option; the scripts pass
    --token=VALUE, and tokens are hex so none starts with "-"."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("prep_launcher", ROOT / "deploy" / "prep_launcher.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    args = launcher._parser().parse_args(["lock", "off", "--token=-abc123"])
    assert args.token == "-abc123"
    for name in ("weekly-outreach-prep.ps1", "weekly-outreach-prep.sh"):
        src = (ROOT / "deploy" / name).read_text(encoding="utf-8")
        assert "--token=" in src and "--token $" not in src and '--token "$' not in src, name
    src = (ROOT / "emailer" / "prep_lock.py").read_text(encoding="utf-8")
    assert "token_hex(" in src and "token_urlsafe(" not in src
