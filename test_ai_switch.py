"""Global AI switch AI_CALLS_ENABLED (owner decision D8, docs/outreach-brief.md).

Default off: no paid AI API request is made anywhere in the app. Every AI entry
point answers 409 ai_disabled (or, on a mixed or background path, records a
clear ai_disabled / skipped status), fail-closed vision gates stay closed, and
everything that does not need AI keeps working.

conftest.py turns the switch on for the rest of the suite (their AI paths are
mocked); this module turns it off again, except where a test says otherwise.
"""
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import app as app_module
import config
from analyzer import ai_switch, visuals
from analyzer.ai_audit import AIAuditor
from analyzer.social_audit import generate_social_outreach
from import_test_support import (client_with_key, csv_text, make_row, seed_designed_lead, seed_lead,
                                 use_temp_db)
from importer import audit_runner
from scrapers.social.base import SocialProfile
from storage import import_store

# Reused outreach fixtures: a temp DB, a fake PDF renderer, a ready sender.
from test_outreach_routes import _queueable, env  # noqa: F401  (env is a fixture)
from test_import_audit_runner import _capture_returning, _fake_check, _shot

ROOT = Path(__file__).resolve().parent
AI_OFF = {"code": "ai_disabled", "message": "AI is turned off (AI_CALLS_ENABLED=false)."}


@pytest.fixture(autouse=True)
def _ai_off(monkeypatch):
    # conftest.py switches AI on for the suite; this module tests the off state.
    monkeypatch.setattr(config, "AI_CALLS_ENABLED", False, raising=False)


@pytest.fixture
def tripwire(monkeypatch):
    """Every provider SDK request records itself and fails, and every key is
    set, so without the switch the code WOULD reach the SDK. Returns the list
    of provider calls (asserting on it, not on exceptions, because the
    provider helpers swallow SDK errors)."""
    import anthropic
    import google.generativeai as genai
    import openai
    from anthropic.resources.messages import Messages
    from openai.resources.chat.completions import Completions

    calls = []

    def boom(name):
        def _call(*a, **k):
            calls.append(name)
            raise RuntimeError(f"{name} was called while AI is off")
        return _call

    monkeypatch.setattr(Messages, "create", boom("anthropic"))
    monkeypatch.setattr(Completions, "create", boom("openai"))
    monkeypatch.setattr(genai.GenerativeModel, "generate_content", boom("gemini"))
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setattr(config, key, "test-key")
    # The app's long lived auditor was built at import, maybe without keys.
    monkeypatch.setattr(app_module.auditor, "_anthropic_client", anthropic.Anthropic(api_key="test-key"))
    monkeypatch.setattr(app_module.auditor, "_openai_client", openai.OpenAI(api_key="test-key"))
    monkeypatch.setattr(app_module.auditor, "_openrouter_client",
                        openai.OpenAI(api_key="test-key", base_url="https://openrouter.ai/api/v1"))
    monkeypatch.setattr(app_module.decision_maker, "_anthropic_client", anthropic.Anthropic(api_key="test-key"))
    return calls


def _ai_off_409(res):
    assert res.status_code == 409, res.text
    assert res.json()["detail"] == AI_OFF


# ---------------------------------------------------------------- default


def test_default_is_off():
    """With no AI_CALLS_ENABLED in the environment (and no .env read), the
    switch is off. Run in a fresh interpreter so nothing patched here leaks."""
    code = (
        "import dotenv; dotenv.load_dotenv = lambda *a, **k: False\n"
        "import config\n"
        "from analyzer import ai_switch\n"
        "print(config.AI_CALLS_ENABLED, ai_switch.ai_enabled())\n"
    )

    def run(value):
        env_vars = {k: v for k, v in os.environ.items() if k != "AI_CALLS_ENABLED"}
        if value is not None:
            env_vars["AI_CALLS_ENABLED"] = value
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env_vars,
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip().splitlines()[-1]

    assert run(None) == "False False"
    assert run("") == "False False"
    assert run("nonsense") == "False False"
    assert run("false") == "False False"
    assert run("true") == "True True"
    assert run("1") == "True True"
    assert run("YES") == "True True"


def test_require_ai_raises_the_documented_error():
    assert ai_switch.ai_enabled() is False
    with pytest.raises(ai_switch.AIDisabled) as exc:
        ai_switch.require_ai()
    assert exc.value.code == "ai_disabled"
    assert str(exc.value) == AI_OFF["message"]


# ---------------------------------------------------------------- no provider call


def test_no_provider_called_when_off(tripwire, monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    client = client_with_key(monkeypatch)

    # 1. Dashboard audit: refused before the (slow, free) capture even starts.
    captured = []

    async def fake_capture(*a, **k):
        captured.append(a)
        return None, None, None

    monkeypatch.setattr(app_module, "generate_audit_screenshot", fake_capture)
    _ai_off_409(client.post("/api/audit", json={"company": "Acme", "website": "https://example.com"}))
    _ai_off_409(client.post("/api/audit", json={"company": "Acme", "website": "https://example.com",
                                                "async_mode": True}))
    assert captured == []

    # 2. History tab "Generate Follow-up".
    monkeypatch.setattr(app_module.db, "get_email_history_by_id", lambda history_id: {
        "company": "Acme", "subject": "Original", "body": "Body", "target_email": "lead@acme.com",
        "website": "acme.com", "message_id": "<a@x.com>",
    })
    _ai_off_409(client.post("/api/generate-followup", json={"history_id": 1}))

    # 3. Import tab draft (text email): the real drafting code, a fake homepage fetch.
    real_draft_lead = app_module.import_drafting.draft_lead
    monkeypatch.setattr(app_module.import_drafting, "draft_lead",
                        lambda lead, auditor, your_name: real_draft_lead(
                            lead, auditor, your_name=your_name, fetch=lambda d: "We bake bread."))
    lead_id = seed_lead()
    _ai_off_409(client.post(f"/api/import/leads/{lead_id}/draft"))
    lead = import_store.get_lead(lead_id)
    assert lead["status"] == "ready" and not lead.get("subject")

    # 4. Social audit: the Instagram reader still works; the AI copy is skipped
    #    with a clear status, never an empty "success".
    profile = SocialProfile(platform="instagram", handle="acme", url="https://instagram.com/acme",
                            followers=3000, bio="candles", posts_last_30_days=0,
                            last_post_age_days=90, uses_video=False, has_link_in_bio=False)
    monkeypatch.setitem(app_module._SOCIAL_ADAPTERS, "instagram", lambda handle: profile)
    r = client.post("/api/social/audit", json={"company": "Acme Candles",
                                               "handles": {"instagram": "https://instagram.com/acme"}})
    assert r.status_code == 200, r.text
    ig = r.json()["results"]["instagram"]
    assert ig["profile"]["followers"] == 3000 and ig["issues"]
    assert ig["outreach"] == {}
    assert ig["outreach_status"] == "ai_disabled"
    assert ig["outreach_note"] == AI_OFF["message"]

    # 5. Every AIAuditor entry point, called directly.
    auditor = AIAuditor()
    auditor._build_prompt = lambda *a, **k: "prompt"  # the prompt itself is not under test
    web = SimpleNamespace(url="https://acme.com")
    lead_row = {"organization": "Acme", "domain": "acme.com", "person_name": "Jane"}
    for call in (
        lambda: auditor.analyze_lead("Acme", None, web),
        lambda: auditor.generate_followup_from_original("Acme", "there", "K", "S", "B"),
        lambda: auditor.generate_import_email(lead_row, "text", "K"),
        lambda: auditor.generate_flaw_email_copy(lead_row, "text", [{"description": "d"}], "K"),
        lambda: auditor.verify_import_email(lead_row, "text", "S", ["P"]),
        lambda: auditor._call_judge("p"),
        lambda: auditor._call_vision_judge("p", "aW1n"),
        lambda: generate_social_outreach("Acme", profile, [], "email"),
        lambda: visuals._call_vision_gate_raw("p", b"img"),
    ):
        with pytest.raises(ai_switch.AIDisabled):
            call()

    # 6. Contact discovery's paid last-resort strategy is skipped, not run.
    assert app_module.decision_maker._find_via_claude_web_fetch("Acme", "https://acme.com") == {}

    # 7. The CLI batch (main.py / scheduler) needs AI for every lead: it stops
    #    before reading a single lead instead of marking each one failed.
    import main as main_module
    read = []
    monkeypatch.setattr(main_module.sheets, "get_pending_leads", lambda: read.append(1) or [])
    monkeypatch.setattr(main_module.ses, "check_quota", lambda: read.append(2) or {})
    asyncio.run(main_module.run_batch())
    assert read == []

    assert tripwire == []


# ---------------------------------------------------------------- vision gates


async def test_vision_gate_stays_closed_when_off(tripwire, monkeypatch, tmp_path):
    # The borderline red-box gate in analyzer/visuals.py: no AI means "not
    # confirmed", never "confirmed".
    assert visuals._vision_confirms_visible_defect(b"img", "Text has low contrast") is False

    # The import audit's per-shot gate: even a judge that would say yes is
    # never asked, and every shot is dropped with the reason (none verified).
    asked = []

    def yes_judge(image, description):
        asked.append(description)
        return True

    kept, dropped = await audit_runner.verify_shots([_shot(tmp_path, 1), _shot(tmp_path, 2)], yes_judge)
    assert asked == [] and kept == []
    assert len(dropped) == 2 and all("AI is off" in d["reason"] for d in dropped)

    # One lead's audit gives no verdict at all (no text_only / no_flaws that
    # could replace a real result): it refuses before the capture.
    monkeypatch.setattr(audit_runner, "_check_url", _fake_check)
    cap = _capture_returning([_shot(tmp_path, 3)])
    with pytest.raises(ai_switch.AIDisabled):
        await audit_runner.audit_one({"id": 1, "domain": "acme.com", "organization": "Acme"},
                                     capture=cap, judge=yes_judge)
    assert cap.calls == [] and asked == []
    assert tripwire == []


def _designed_snapshot(lead_id):
    lead = import_store.get_lead(lead_id)
    keys = ("status", "audit_status", "audit_error", "flaw_shots", "html_body", "design_json",
            "subject", "body", "audited_at")
    return {k: lead.get(k) for k in keys}


def test_import_audit_route_refuses_and_keeps_a_designed_lead(tripwire, monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    audit_runner._reset_for_tests()
    client = client_with_key(monkeypatch)
    lead_id = seed_designed_lead(tmp_path)
    batch_id = import_store.get_lead(lead_id)["batch_id"]
    before = _designed_snapshot(lead_id)
    assert before["audit_status"] == "done" and before["html_body"] and before["flaw_shots"]

    started = []
    monkeypatch.setattr(audit_runner, "_run", lambda *a, **k: started.append(a))
    # Explicitly re-selected, and by the default "next leads" selection.
    _ai_off_409(client.post(f"/api/import/batches/{batch_id}/audit", json={"lead_ids": [lead_id]}))
    _ai_off_409(client.post(f"/api/import/batches/{batch_id}/audit", json={}))
    assert started == []
    assert _designed_snapshot(lead_id) == before
    assert audit_runner.progress()["running"] is False
    assert tripwire == []


async def test_import_audit_runner_guard_writes_nothing_when_off(tripwire, monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    audit_runner._reset_for_tests()
    monkeypatch.setattr(audit_runner, "_check_url", _fake_check)
    lead_id = seed_designed_lead(tmp_path)
    before = _designed_snapshot(lead_id)
    cap = _capture_returning([_shot(tmp_path, 1)])

    # Any other caller of the runner: refused before a lead is queued.
    with pytest.raises(ai_switch.AIDisabled):
        audit_runner.start_audit([lead_id], capture=cap, judge=lambda i, d: True)
    assert _designed_snapshot(lead_id) == before
    assert audit_runner.progress()["running"] is False

    # AI switched off while a run is queued: the run stops, writes no verdict,
    # and the lead gets its earlier audit (and draft) back.
    monkeypatch.setattr(config, "AI_CALLS_ENABLED", True)
    assert audit_runner.start_audit([lead_id], capture=cap, judge=lambda i, d: True)
    monkeypatch.setattr(config, "AI_CALLS_ENABLED", False)
    await audit_runner._task
    assert cap.calls == []
    assert _designed_snapshot(lead_id) == before
    audit_runner._reset_for_tests()
    assert tripwire == []


# ---------------------------------------------------------------- non-AI still works


def test_non_ai_routes_work_when_off(env):
    # Outreach: create, manual audit (outreach/audits.py), queue (template copy
    # from outreach/copy.py plus the client PDF), replies and analytics.
    lead_id = _queueable(env)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 200, r.text
    assert env.get(f"/api/outreach/leads/{lead_id}/pdf").status_code == 200
    assert env.get("/api/outreach/leads").status_code == 200
    assert env.get("/api/outreach/replies").status_code == 200
    assert env.get("/api/outreach/analytics/weekly").status_code == 200
    assert env.get("/api/outreach/followups").status_code == 200

    # Import without AI copy: upload and listing.
    rows = [make_row(email="a@a.com", domain="a.com")]
    r = env.post("/api/import/upload", json={"filename": "f.csv", "csv_text": csv_text(rows)})
    assert r.status_code == 200, r.text
    assert env.get("/api/import/batches").status_code == 200

    # Sending state and history.
    assert env.get("/api/sending/status").status_code == 200
    assert env.get("/api/history").status_code == 200


# ---------------------------------------------------------------- switch on


def test_switch_on_allows_calls(monkeypatch, tmp_path):
    from anthropic.resources.messages import Messages
    import anthropic

    monkeypatch.setattr(config, "AI_CALLS_ENABLED", True)
    calls = []

    def fake_create(self, **kwargs):
        calls.append(kwargs.get("model"))
        if kwargs.get("tools"):
            block = SimpleNamespace(type="tool_use", input={"subject": "Re: Original", "body": "Following up."})
        else:
            block = SimpleNamespace(type="text", text='{"visible": true}')
        return SimpleNamespace(content=[block], usage=SimpleNamespace(input_tokens=10, output_tokens=5))

    monkeypatch.setattr(Messages, "create", fake_create)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(config, "GEMINI_API_KEY", None)
    monkeypatch.setattr(config, "OPENAI_API_KEY", None)
    monkeypatch.setattr(app_module.auditor, "_anthropic_client", anthropic.Anthropic(api_key="test-key"))
    use_temp_db(monkeypatch, tmp_path)
    client = client_with_key(monkeypatch)
    monkeypatch.setattr(app_module.db, "get_email_history_by_id", lambda history_id: {
        "company": "Acme", "subject": "Original", "body": "Body", "target_email": "lead@acme.com",
        "website": "acme.com", "message_id": "<a@x.com>",
    })

    r = client.post("/api/generate-followup", json={"history_id": 1})
    assert r.status_code == 200, r.text
    assert r.json()["subject"] == "Re: Original"
    assert visuals._vision_confirms_visible_defect(b"img", "Text has low contrast") is True
    assert len(calls) == 2


# ---------------------------------------------------------------- status + UI


def test_status_exposes_ai_enabled(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    client = client_with_key(monkeypatch)
    r = client.get("/api/sending/status")
    assert r.status_code == 200, r.text
    assert r.json()["ai_enabled"] is False
    # The pause and weekly cap routes answer with the same status object.
    assert client.post("/api/sending/pause", json={"paused": True}).json()["ai_enabled"] is False
    assert client.post("/api/sending/weekly-cap", json={"cap": 30}).json()["ai_enabled"] is False

    monkeypatch.setattr(config, "AI_CALLS_ENABLED", True)
    assert client.get("/api/sending/status").json()["ai_enabled"] is True


def test_frontend_handles_ai_disabled():
    errors = (ROOT / "frontend" / "src" / "apiErrors.js").read_text(encoding="utf-8")
    assert "'ai_disabled'" in errors and "AI is off" in errors
    banner = (ROOT / "frontend" / "src" / "SendingBanner.jsx").read_text(encoding="utf-8")
    # shown only when the status says off; unknown (no status yet) shows nothing
    assert "if (status?.ai_enabled !== false) return null;" in banner and "AI is off" in banner
    app_src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "outreach_status === 'ai_disabled'" in app_src
    # The AI buttons read the error through the shared helper, never as a raw object.
    assert "alert(`Could not draft a follow-up: ${errText(err)}`)" in app_src
    assert "finishAudit({ error: errText(err) })" in app_src
