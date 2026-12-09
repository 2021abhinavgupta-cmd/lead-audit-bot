"""Outreach lead API (Task 7): add from Social / Full Audit / Import, edit,
archive off target (preview, then confirm), and the queue step that renders
the day 1 copy and builds the client PDF from the manual audit (D5)."""
import hashlib
import json
import os
import sqlite3
from datetime import date, datetime, timedelta

import pytest

import app as app_module
from import_test_support import client_with_key, make_outreach_ready, seed_lead, use_temp_db
from outreach import audits, service, store
from reporting import report as reporting_report
from storage import db, import_store

TODAY = datetime.now(audits.IST).date()
LAST_POST = TODAY - timedelta(days=35)
REPLY_TO = "kshitij@outreach-mmga.example"
FAKE_PDF = b"%PDF-1.4 fake"


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "PDF_DIR", str(tmp_path / "outreach_pdfs"))
    monkeypatch.setattr(audits, "SHOTS_DIR", str(tmp_path / "outreach_shots"))
    # Pin "today" to the module's TODAY, so a run that crosses midnight IST
    # does not age every audit by a day half way through.
    monkeypatch.setattr(app_module, "_outreach_today", lambda: TODAY)
    make_outreach_ready(monkeypatch, REPLY_TO)
    rendered = []

    async def fake_render(html, margin_mm=0):
        rendered.append({"html": html, "margin_mm": margin_mm})
        return FAKE_PDF

    monkeypatch.setattr(reporting_report, "render_pdf", fake_render)
    client = client_with_key(monkeypatch)
    client.rendered = rendered
    return client


def _snapshot(followers=12000, posts=9):
    return {
        "platform": "instagram",
        "profile": {"platform": "instagram", "handle": "glowco", "analyzed": True, "activity_known": True,
                    "followers": followers, "following": 300, "posts_count": 480,
                    "posts_last_30_days": posts},
        "issues": [{"severity": "medium", "label": "Thin or empty bio", "detail": "The bio has one line."}],
        "lead_score": {"score": 70, "label": "strong", "reasons": ["Posts often"]},
        "outreach": {"subject": "an old AI email", "body": "never stored"},
    }


def _payload(**over) -> dict:
    p = {
        "company": "Glow Co", "contact_name": "Asha Rao", "email": "founder@glowco.in",
        "instagram_handle": "@GlowCo", "website": "glowco.in", "industry": "d2c_ecommerce",
        "geography": "india", "revenue_band": "under_5cr", "sells_d2c": True, "brand_visible": True,
        "source": "social", "auto_snapshot": _snapshot(),
    }
    p.update(over)
    return p


def _audit(**over) -> dict:
    a = {
        "auditor": "Claude",
        "audited_on": TODAY.isoformat(),
        "brand_observation": "The bio link still opens the Diwali gift page, and the contact line is cut off.",
        "stat_choice": "last_post",
        "numbers": {
            "followers": 12400, "following": 310, "posts_count": 486, "posts_last_30_days": 2,
            "median_likes": 85, "median_comments": 4, "last_post_date": LAST_POST.isoformat(),
            "other": [{"label": "story highlights seen", "value": "777"}],
        },
        "findings": [
            {"severity": "high", "label": "Bio link opens an old gift page",
             "detail": "Tapping the link in the bio lands on last season's gift page.",
             "why": "People who tap the link want the current range and find an old offer instead.",
             "fix": "Point the link at the current collection page."},
            {"severity": "medium", "label": "Contact line is cut off",
             "detail": "The phone line in the bio stops halfway.",
             "why": "A visitor who wants to call cannot see the whole number.",
             "fix": "Rewrite the contact line so it fits on one line."},
            {"severity": "low", "label": "Another account's reel in the grid",
             "detail": "A reel from a different account sits in the main grid.",
             "why": "Visitors may not know whose page they are on.",
             "fix": "Remove it from the grid or pin your own reels above it."},
        ],
    }
    a.update(over)
    return a


def _create(client, **over) -> dict:
    r = client.post("/api/outreach/leads", json=_payload(**over))
    assert r.status_code == 200, r.text
    return r.json()["lead"]


def _save_audit(client, lead_id, **over):
    r = client.put(f"/api/outreach/leads/{lead_id}/audit", json=_audit(**over))
    assert r.status_code == 200, r.text


def _queueable(client, **over) -> int:
    lead = _create(client, **over)
    _save_audit(client, lead["id"])
    return lead["id"]


def _rows(table: str) -> int:
    conn = sqlite3.connect(db.DB_PATH)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------- create

def test_create_from_social_payload_scores_and_sets_status(env):
    lead = _create(env)
    assert lead["status"] == "ready"
    assert lead["instagram_handle"] == "glowco" and lead["email"] == "founder@glowco.in"
    assert lead["score"] == 5 and lead["score_json"]["criteria"]["followers_in_range"] is True
    assert lead["source"] == "social"
    stored = store.get_lead(lead["id"])
    snap = stored["auto_snapshot_json"]
    assert snap["profile"]["followers"] == 12000 and snap["issues"][0]["label"] == "Thin or empty bio"
    assert "outreach" not in snap  # the old AI email is never kept
    auto = audits.get_audits(lead["id"])["auto"]
    assert auto is not None and auto["findings"][0]["label"] == "Thin or empty bio"


def test_create_takes_the_handle_from_the_snapshot_and_full_audit_source(env):
    lead = _create(env, instagram_handle="", source="full_audit")
    assert lead["instagram_handle"] == "glowco" and lead["source"] == "full_audit"


def test_create_without_handle_is_needs_research_and_cannot_queue(env):
    lead = _create(env, instagram_handle="", auto_snapshot=None)
    assert lead["status"] == "needs_research" and lead["score"] == 0
    r = env.post(f"/api/outreach/leads/{lead['id']}/queue")
    assert r.status_code == 409
    blockers = " ".join(r.json()["detail"]["blockers"])
    assert "Instagram handle" in blockers
    assert store.get_lead(lead["id"])["status"] == "needs_research"


def test_duplicate_email_or_handle_409(env):
    first = _create(env)
    r = env.post("/api/outreach/leads", json=_payload(instagram_handle="otherbrand"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "duplicate"
    assert r.json()["detail"]["lead_id"] == first["id"]
    r = env.post("/api/outreach/leads", json=_payload(email="someone@else.in",
                                                      instagram_handle="instagram.com/GlowCo"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "duplicate"
    # an archived lead does not block a new one
    store.archive(first["id"], "other_off_target")
    assert env.post("/api/outreach/leads", json=_payload()).status_code == 200


def test_create_rejects_unknown_fields_and_values(env):
    assert env.post("/api/outreach/leads", json=_payload(geography="mars")).status_code == 422
    assert env.post("/api/outreach/leads", json=_payload(colour="red")).status_code == 422
    assert env.post("/api/outreach/leads", json=_payload(status="queued")).status_code == 422


def test_create_from_import_maps_geography_and_skips_archived_and_suppressed(env):
    india = seed_lead(email="a@brand.in", organization="Brand A", country="india", industry="cosmetics")
    uae = seed_lead(email="b@brand.ae", organization="Brand B", country="united arab emirates")
    archived = seed_lead(email="c@brand.in", organization="Brand C", country="india")
    import_store.archive_lead(archived, "agriculture")
    suppressed = seed_lead(email="d@brand.in", organization="Brand D", country="india")
    db.add_suppression("d@brand.in")

    r = env.post("/api/outreach/leads/from-import", json={"import_lead_ids": [india, uae, archived, suppressed, 999]})
    assert r.status_code == 200, r.text
    out = r.json()
    created = {c["email"]: c for c in out["created"]}
    assert set(created) == {"a@brand.in", "b@brand.ae"}
    assert created["a@brand.in"]["geography"] == "india" and created["b@brand.ae"]["geography"] == "uae"
    assert created["a@brand.in"]["status"] == "needs_research"
    assert created["a@brand.in"]["company"] == "Brand A" and created["a@brand.in"]["source"] == "import"
    assert created["a@brand.in"]["source_ref"] == str(india)
    assert created["a@brand.in"]["contact_name"] == "Jane Doe"
    skipped = {s["id"]: s["reason"] for s in out["skipped"]}
    assert skipped == {archived: "archived", suppressed: "suppressed", 999: "not_found"}
    # a second send of the same lead is a duplicate, not a second row
    again = env.post("/api/outreach/leads/from-import", json={"import_lead_ids": [india]}).json()
    assert again["created"] == [] and again["skipped"] == [{"id": india, "reason": "duplicate"}]


# ---------------------------------------------------------------- list, get, meta

def test_list_get_and_meta(env):
    lead = _create(env)
    other = _create(env, email="x@y.in", instagram_handle="ybrand", geography="uae")
    store.archive(other["id"], "it_services")
    listed = env.get("/api/outreach/leads").json()["leads"]
    assert [l["id"] for l in listed] == [lead["id"]]
    assert "auto_snapshot_json" not in listed[0]
    both = env.get("/api/outreach/leads?include_archived=true").json()["leads"]
    assert {l["id"] for l in both} == {lead["id"], other["id"]}
    assert env.get("/api/outreach/leads?geography=uae").json()["leads"] == []
    got = env.get(f"/api/outreach/leads/{lead['id']}").json()
    assert got["lead"]["id"] == lead["id"] and isinstance(got["blockers"], list)
    assert env.get("/api/outreach/leads/9999").status_code == 404
    meta = env.get("/api/outreach/meta").json()
    assert "d2c_ecommerce" in meta["industries"] and "uk_sg" in meta["geographies"]
    assert "over_50cr" in meta["revenue_bands"] and "agriculture" in meta["archive_reasons"]
    assert "needs_research" in meta["statuses"]


# ---------------------------------------------------------------- queue gates

def _set(lead_id, **fields):
    store.update_lead(lead_id, **fields)


def _blockers(client, lead_id) -> str:
    r = client.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 409, r.text
    assert store.get_lead(lead_id)["status"] != "queued"
    return " | ".join(r.json()["detail"]["blockers"])


def _raw_audit(lead_id, **over):
    """Write a manual audit row directly (shapes the API would refuse)."""
    a = _audit()
    a.update(over)
    conn = sqlite3.connect(db.DB_PATH)
    try:
        audits._upsert(conn, lead_id, "manual", a, auditor="Claude")
        conn.commit()
    finally:
        conn.close()


@pytest.mark.parametrize("case,expected", [
    ("archived", "archived"),
    ("no_handle", "Instagram handle"),
    ("bad_industry", "approved list"),
    ("geography_other", "Other"),
    ("over_50cr", "50 Cr"),
    ("score_3", "score is 3"),
    ("no_manual_audit", "manual audit"),
    ("empty_observation", "brand observation"),
    ("two_findings", "at least 3 findings"),
    ("suppressed", "suppression list"),
    ("no_email", "email address"),
    ("finding_without_why", "Finding 2 needs why and fix"),
    ("already_emailed", "Already emailed"),
    ("duplicate", "Another active lead has this email or handle"),
])
def test_queue_blocked_reasons(env, case, expected):
    lead = _create(env)
    lead_id = lead["id"]
    if case != "no_manual_audit":
        _save_audit(env, lead_id)
    if case == "archived":
        store.archive(lead_id, "b2b_manufacturer")
    elif case == "no_handle":
        r = env.patch(f"/api/outreach/leads/{lead_id}", json={"instagram_handle": ""})
        assert r.status_code == 200, r.text
    elif case == "bad_industry":
        _set(lead_id, industry="Information Technology & Services")
    elif case == "geography_other":
        _set(lead_id, geography="other")
    elif case == "over_50cr":
        _set(lead_id, revenue_band="over_50cr")
    elif case == "score_3":
        _set(lead_id, brand_visible=False, sells_d2c=True)
        # followers in range + has instagram + sells d2c = 3 (posts 2 in the audit)
    elif case == "empty_observation":
        _raw_audit(lead_id, brand_observation="")
    elif case == "two_findings":
        _raw_audit(lead_id, findings=_audit()["findings"][:2])
    elif case == "suppressed":
        db.add_suppression("founder@glowco.in")
    elif case == "no_email":
        _set(lead_id, email=None)
    elif case == "finding_without_why":
        findings = _audit()["findings"]
        findings[1] = dict(findings[1], why="", fix="Rewrite it.")
        _raw_audit(lead_id, findings=findings)
    elif case == "already_emailed":
        db.log_email("Glow Co", "glowco.in", " Founder@GlowCo.in ", "old@sender.example", "s", "b",
                     variant="import-automation")
    elif case == "duplicate":
        # a concurrent create can slip past the create time check
        store.create_lead({"company": "Glow Twin", "email": "founder@glowco.in", "instagram_handle": "glowtwin"})
    assert expected in _blockers(env, lead_id)
    assert env.rendered == []  # no PDF is built for a blocked lead


def test_an_old_audit_blocks_the_queue(env, monkeypatch):
    lead_id = _create(env)["id"]
    _save_audit(env, lead_id, audited_on=(TODAY - timedelta(days=15)).isoformat())
    assert "the audit is 15 days old, re-audit before queueing" in _blockers(env, lead_id).lower()
    monkeypatch.setattr(app_module.config, "OUTREACH_AUDIT_MAX_AGE_DAYS", 20)
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200


def test_audit_age_limit_is_inclusive(env):
    assert service.audit_age_problem({"audited_on": (TODAY - timedelta(days=14)).isoformat()}, TODAY) is None
    assert "15 days old" in service.audit_age_problem(
        {"audited_on": (TODAY - timedelta(days=15)).isoformat()}, TODAY)


def test_missing_variables_use_their_own_code(env):
    lead_id = _queueable(env)
    _raw_audit(lead_id, brand_observation="", numbers={})
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "missing_variables"
    assert "brand_observation" in detail["missing"] and "instagram_stat" in detail["missing"]


def test_a_day4_that_cannot_fit_blocks_with_its_message(env, monkeypatch):
    lead_id = _queueable(env)
    from outreach import copy as outreach_copy

    def too_long(*a, **k):
        raise ValueError("the day 4 breakdown is 140 words, at most 100; shorten the finding labels")

    monkeypatch.setattr(outreach_copy, "render_day4", too_long)
    assert "shorten the finding labels" in _blockers(env, lead_id)


def test_copy_rule_problems_block_the_queue(env, monkeypatch):
    lead_id = _queueable(env)
    from outreach import copy as outreach_copy
    real = outreach_copy.render_day1

    def with_a_bad_number(lead, audit, today):
        subject, body, variant = real(lead, audit, today)
        return subject, body.replace("Hi Asha,", "Hi Asha, 9999 brands asked me."), variant

    monkeypatch.setattr(outreach_copy, "render_day1", with_a_bad_number)
    assert "9999" in _blockers(env, lead_id)


# ---------------------------------------------------------------- queue

def test_queue_renders_copy_and_builds_pdf(env):
    lead_id = _queueable(env)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 200, r.text
    lead = store.get_lead(lead_id)
    assert lead["status"] == "queued" and lead["queued_at"]
    assert lead["subject_1"] == "Glow Co, one thing I noticed"
    assert "@glowco" in lead["body_1"] and lead["variant_1"] == "outreach-d1-india"
    assert len(lead["body_1"].split()) <= 100
    sha = hashlib.sha256(FAKE_PDF).hexdigest()
    assert lead["pdf_sha256"] == sha
    assert os.path.basename(lead["pdf_path"]) == f"{lead_id}-{sha[:12]}.pdf"
    with open(lead["pdf_path"], "rb") as fh:
        assert hashlib.sha256(fh.read()).hexdigest() == sha
    assert os.path.dirname(os.path.realpath(lead["pdf_path"])) == os.path.realpath(service.PDF_DIR)

    assert len(env.rendered) == 1
    html = env.rendered[0]["html"]
    assert env.rendered[0]["margin_mm"] == 0
    assert "People who tap the link want the current range" in html  # the manual why
    assert "Point the link at the current collection page." in html  # the manual fix
    assert REPLY_TO in html
    assert "@mmga.agency" not in html
    assert "777" not in html and "story highlights seen" not in html  # numbers.other never rendered
    assert "Thin or empty bio" not in html  # the auto snapshot's issues are not the client audit

    pdf = env.get(f"/api/outreach/leads/{lead_id}/pdf")
    assert pdf.status_code == 200 and pdf.content == FAKE_PDF
    assert pdf.headers["content-type"] == "application/pdf"


def test_queue_without_an_outreach_mailbox_is_blocked(env, monkeypatch):
    lead_id = _queueable(env)
    monkeypatch.setattr(app_module.config, "OUTREACH_FROM_EMAIL", "", raising=False)
    assert "outreach mailbox" in _blockers(env, lead_id)


def test_a_failed_pdf_leaves_the_lead_ready(env, monkeypatch):
    lead_id = _queueable(env)

    async def broken(html, margin_mm=0):
        raise RuntimeError("chromium crashed")

    monkeypatch.setattr(reporting_report, "render_pdf", broken)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 500 and r.json()["detail"]["code"] == "pdf_failed"
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready" and not lead["pdf_path"] and not lead["subject_1"]


def test_an_audit_saved_while_the_pdf_renders_is_not_queued_stale(env, monkeypatch):
    lead_id = _queueable(env)

    async def edit_meanwhile(html, margin_mm=0):
        _raw_audit(lead_id, brand_observation="A different observation about the grid.")
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("UPDATE outreach_audits SET updated_at = '2999-01-01 00:00:00' WHERE lead_id = ?", (lead_id,))
        conn.commit()
        conn.close()
        return FAKE_PDF

    monkeypatch.setattr(reporting_report, "render_pdf", edit_meanwhile)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_changed"
    assert store.get_lead(lead_id)["status"] == "ready"
    assert not os.path.isdir(service.PDF_DIR) or not os.listdir(service.PDF_DIR)


def test_an_audit_save_racing_the_queue_commit_fails_its_compare_and_set(env, monkeypatch):
    """The audit is saved after the queue step checked the audit's version but
    before its lead compare and set (here: while the PDF file is written). The
    save bumps the lead's updated_at unconditionally, even when rescoring
    fails, so the stale render is never queued."""
    lead_id = _queueable(env)
    real_write = service._write_pdf

    def broken_score(*a, **k):
        raise RuntimeError("scoring down")

    def save_meanwhile(lid, pdf):
        lead = store.get_lead(lid)
        clean, problems = audits.validate_manual_audit(
            _audit(brand_observation="A different observation about the grid."), lead=lead)
        assert not problems
        monkeypatch.setattr(audits.leads, "score", broken_score)
        before = store.get_lead(lid)["updated_at"]
        audits.save_manual_audit(lid, clean, auditor="Claude")
        assert store.get_lead(lid)["updated_at"] != before
        return real_write(lid, pdf)

    monkeypatch.setattr(service, "_write_pdf", save_meanwhile)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_changed"
    assert store.get_lead(lead_id)["status"] == "ready"


def test_an_audit_save_unqueues_in_the_same_transaction_as_the_audit(env, monkeypatch):
    """The un-queue is not a second write after the audit commit: with
    store.update_lead failing the save still leaves the lead ready, copy
    cleared, version bumped (never the new audit next to the old copy)."""
    lead_id = _queueable(env)
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    before = store.get_lead(lead_id)

    def refuse(*a, **k):
        raise RuntimeError("a second write would fail here")

    clean, problems = audits.validate_manual_audit(
        _audit(brand_observation="A different observation about the grid."), lead=before)
    assert not problems
    with monkeypatch.context() as m:
        m.setattr(store, "update_lead", refuse)
        saved = audits.save_manual_audit(lead_id, clean, auditor="Claude")
    lead = store.get_lead(lead_id)
    assert saved["unqueued"] is True
    assert lead["status"] == "ready" and not lead["subject_1"] and not lead["body_1"]
    assert not lead["pdf_path"] and not lead["queued_at"]
    assert lead["updated_at"] != before["updated_at"]


def test_patch_on_queued_lead_unqueues_and_removes_rendered_copy(env):
    lead_id = _queueable(env)
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    pdf_path = store.get_lead(lead_id)["pdf_path"]
    r = env.patch(f"/api/outreach/leads/{lead_id}", json={"contact_name": "Meera"})
    assert r.status_code == 200, r.text
    assert r.json()["unqueued"] is True
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready" and lead["contact_name"] == "Meera"
    for name in ("subject_1", "body_1", "variant_1", "pdf_path", "pdf_sha256", "queued_at"):
        assert not lead[name], name
    assert not os.path.exists(pdf_path)


def test_patch_recomputes_status_and_score_when_the_handle_changes(env):
    lead = _create(env, instagram_handle="", auto_snapshot=None)
    assert lead["status"] == "needs_research"
    r = env.patch(f"/api/outreach/leads/{lead['id']}", json={"instagram_handle": "https://instagram.com/GlowCo/"})
    assert r.status_code == 200, r.text
    got = r.json()["lead"]
    assert got["status"] == "ready" and got["instagram_handle"] == "glowco"
    r = env.patch(f"/api/outreach/leads/{lead['id']}", json={"instagram_handle": ""})
    assert r.json()["lead"]["status"] == "needs_research" and r.json()["lead"]["score"] == 0


def test_patch_rejects_status_and_duplicates_and_locked_leads(env):
    a = _create(env)
    b = _create(env, email="other@brand.in", instagram_handle="otherbrand")
    assert env.patch(f"/api/outreach/leads/{a['id']}", json={"status": "queued"}).status_code == 422
    r = env.patch(f"/api/outreach/leads/{b['id']}", json={"email": "FOUNDER@glowco.in"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "duplicate"
    store.update_lead(a["id"], status="sent_1")
    r = env.patch(f"/api/outreach/leads/{a['id']}", json={"email": "new@glowco.in"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_in_sequence"


def test_unqueue_and_archive_a_queued_lead(env):
    lead_id = _queueable(env)
    assert env.post(f"/api/outreach/leads/{lead_id}/unqueue").status_code == 409  # not queued yet
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    r = env.post(f"/api/outreach/leads/{lead_id}/unqueue")
    assert r.status_code == 200 and r.json()["lead"]["status"] == "ready"
    assert not store.get_lead(lead_id)["subject_1"]
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    r = env.post(f"/api/outreach/leads/{lead_id}/archive", json={"reason": "other_off_target"})
    assert r.status_code == 200
    lead = store.get_lead(lead_id)
    assert lead["archived_reason"] == "other_off_target" and lead["status"] == "ready"
    assert not lead["pdf_path"]
    assert env.post(f"/api/outreach/leads/{lead_id}/archive", json={"reason": "nope"}).status_code == 422
    r = env.post(f"/api/outreach/leads/{lead_id}/unarchive")
    assert r.status_code == 200 and store.get_lead(lead_id)["archived_at"] is None


# ---------------------------------------------------------------- archive off target

def test_off_target_preview_then_confirm_archives_and_nothing_is_deleted(env):
    agri = seed_lead(email="a@farm.in", organization="Green Seeds Pvt Ltd", industry="Farming", country="india")
    it = seed_lead(email="b@soft.in", organization="Acme Infotech", industry="Information Technology & Services",
                   country="india")
    consumer = seed_lead(email="c@glow.in", organization="Glow Beauty", industry="Cosmetics", country="india")
    mfg = _create(env, email="ops@steel.in", instagram_handle="steelco", company="Shree Steel Industries",
                  industry="Steel manufacturing")
    keep = _create(env)
    before = {t: _rows(t) for t in ("import_leads", "outreach_leads", "outreach_audits")}

    r = env.post("/api/outreach/archive-off-target", json={"dry_run": True})
    assert r.status_code == 200, r.text
    preview = r.json()
    imp = {i["id"]: i for i in preview["import"]}
    out = {i["id"]: i for i in preview["outreach"]}
    assert set(imp) == {agri, it} and set(out) == {mfg["id"]}
    assert imp[agri]["reason"] == "agriculture" and imp[agri]["matched"]
    assert imp[it]["reason"] == "it_services" and imp[it]["name"] == "Acme Infotech"
    assert out[mfg["id"]]["reason"] == "b2b_manufacturer" and out[mfg["id"]]["matched"]
    # the preview archives nothing
    assert import_store.get_lead(agri)["archived_at"] is None
    assert store.get_lead(mfg["id"])["archived_at"] is None

    # the user confirms only some of them
    r = env.post("/api/outreach/archive-off-target", json={"dry_run": False, "items": [
        {"kind": "import", "id": agri, "reason": "agriculture"},
        {"kind": "outreach", "id": mfg["id"], "reason": "b2b_manufacturer"},
        {"kind": "import", "id": 99999, "reason": "agriculture"},
    ]})
    assert r.status_code == 200, r.text
    result = r.json()
    assert {(a["kind"], a["id"]) for a in result["archived"]} == {("import", agri), ("outreach", mfg["id"])}
    assert result["skipped"] == [{"kind": "import", "id": 99999, "reason": "not_found"}]
    assert import_store.get_lead(agri)["archived_reason"] == "agriculture"
    assert import_store.get_lead(it)["archived_at"] is None  # not confirmed, not archived
    assert import_store.get_lead(consumer)["archived_at"] is None
    assert store.get_lead(mfg["id"])["archived_reason"] == "b2b_manufacturer"
    assert store.get_lead(keep["id"])["archived_at"] is None
    assert {t: _rows(t) for t in before} == before  # nothing deleted

    again = env.post("/api/outreach/archive-off-target", json={"dry_run": True}).json()
    assert {i["id"] for i in again["import"]} == {it} and again["outreach"] == []


def test_archive_confirm_needs_items_and_valid_reasons(env):
    lead = seed_lead(email="a@farm.in", organization="Green Seeds", industry="Farming", country="india")
    r = env.post("/api/outreach/archive-off-target", json={"dry_run": False, "items": []})
    assert r.status_code == 422
    r = env.post("/api/outreach/archive-off-target", json={"dry_run": False, "items": [
        {"kind": "import", "id": lead, "reason": "not_a_reason"}]})
    assert r.status_code == 422
    assert import_store.get_lead(lead)["archived_at"] is None


def test_import_facets_and_batch_counts_exclude_archived(env):
    a = seed_lead(email="a@x.in", industry="Farming")
    import_store.archive_lead(a, "agriculture")
    seed_lead(email="b@x.in", industry="Cosmetics")
    batch_id = import_store.get_lead(a)["batch_id"]
    assert "Farming" not in import_store.facets(batch_id)["industry"]
    batches = {b["id"]: b for b in import_store.list_batches()}
    assert sum(batches[batch_id]["status_counts"].values()) == 0


# ---------------------------------------------------------------- import send

def test_archived_import_lead_cannot_be_sent(env, monkeypatch):
    class _Sender:
        calls = []

        def send_email(self, *a, **k):
            self.calls.append(a)
            return "<x@y>"

    sender = _Sender()
    monkeypatch.setattr(app_module, "ses", sender)
    monkeypatch.setattr(app_module.config, "MAILING_ADDRESS", "1 Example Road, Mumbai")
    lead_id = seed_lead(status="approved", subject="Stored subject", body="Stored body")
    import_store.archive_lead(lead_id, "b2b_manufacturer")
    r = env.post("/api/send", json={
        "email": "jane@acme.com", "subject": "s", "body": "b", "company": "Acme Bank",
        "website": "acme.com", "import_lead_id": lead_id, "acknowledge_warnings": True,
    })
    assert r.status_code == 409, r.text
    assert "archived" in r.text
    assert sender.calls == []
    assert import_store.get_lead(lead_id)["status"] == "approved"


# ---------------------------------------------------------------- review fixes

def test_unarchive_refuses_when_another_active_lead_holds_the_email_or_handle(env):
    first = _create(env)
    store.archive(first["id"], "other_off_target")
    second = _create(env)  # same email and handle: allowed while the first is archived
    r = env.post(f"/api/outreach/leads/{first['id']}/unarchive")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "duplicate" and r.json()["detail"]["lead_id"] == second["id"]
    assert store.get_lead(first["id"])["archived_at"] is not None
    store.archive(second["id"], "other_off_target")
    assert env.post(f"/api/outreach/leads/{first['id']}/unarchive").status_code == 200


def test_a_lead_from_a_sent_import_lead_is_blocked_as_already_emailed(env):
    import_id = seed_lead(email="founder@glowco.in", organization="Glow Co", country="india")
    created = env.post("/api/outreach/leads/from-import", json={"import_lead_ids": [import_id]}).json()["created"]
    lead_id = created[0]["id"]
    r = env.patch(f"/api/outreach/leads/{lead_id}", json={
        "instagram_handle": "glowco", "industry": "d2c_ecommerce", "sells_d2c": True, "brand_visible": True})
    assert r.status_code == 200, r.text
    _save_audit(env, lead_id)
    assert env.get(f"/api/outreach/leads/{lead_id}").json()["blockers"] == []
    import_store.update_lead(import_id, status="sent")
    assert "Already emailed" in _blockers(env, lead_id)


def test_has_been_emailed_matches_co_recipients_and_exempts_only_named_rows(env):
    db.log_email("A", "", "lead@x.example", REPLY_TO, "s", "b", extra_emails=["Co.Founder@X.example"])
    row = _rows("email_history")  # the id of the only row
    assert db.has_been_emailed("co.founder@x.example")
    assert db.has_been_emailed(" LEAD@x.example ")
    assert not db.has_been_emailed("founder@x.example"), "a substring of another address is not a match"
    # Explicit exemption only: a later touch passes the lead's own day 1 row.
    assert not db.has_been_emailed("lead@x.example", exclude_history_ids=[row])
    assert not db.has_been_emailed("co.founder@x.example", exclude_history_ids=[row])
    assert db.has_been_emailed("lead@x.example", exclude_history_ids=[row + 1])


def test_a_co_recipient_of_an_earlier_send_is_blocked_as_already_emailed(env):
    lead_id = _queueable(env)
    db.log_email("Other", "", "someone@else.example", REPLY_TO, "s", "b", extra_emails=["founder@glowco.in"])
    assert "Already emailed" in _blockers(env, lead_id)


def test_create_from_import_skips_already_emailed(env):
    sent = seed_lead(email="a@brand.in", organization="Brand A", country="india", status="sent")
    mailed = seed_lead(email="b@brand.in", organization="Brand B", country="india")
    db.log_email("Brand B", "brand.in", "B@Brand.in", "old@sender.example", "s", "b", variant="short")
    fresh = seed_lead(email="c@brand.in", organization="Brand C", country="india")
    out = env.post("/api/outreach/leads/from-import", json={"import_lead_ids": [sent, mailed, fresh]}).json()
    assert [c["email"] for c in out["created"]] == ["c@brand.in"]
    assert out["skipped"] == [{"id": sent, "reason": "already_emailed"},
                              {"id": mailed, "reason": "already_emailed"}]


@pytest.mark.parametrize("change", ["edit_same_second", "archive_without_touching_updated_at"])
def test_a_lead_changed_or_archived_while_the_pdf_renders_is_not_queued(env, monkeypatch, change):
    lead_id = _queueable(env)

    async def change_meanwhile(html, margin_mm=0):
        if change == "edit_same_second":
            store.update_lead(lead_id, contact_name="Meera")
        else:
            conn = sqlite3.connect(db.DB_PATH)
            conn.execute("UPDATE outreach_leads SET archived_at = '2026-01-01 00:00:00', "
                         "archived_reason = 'other_off_target' WHERE id = ?", (lead_id,))
            conn.commit()
            conn.close()
        return FAKE_PDF

    monkeypatch.setattr(reporting_report, "render_pdf", change_meanwhile)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_changed"
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready" and not lead["subject_1"] and not lead["pdf_path"]
    assert not os.path.isdir(service.PDF_DIR) or not os.listdir(service.PDF_DIR)


def test_saving_the_audit_of_a_queued_lead_removes_its_pdf(env):
    lead_id = _queueable(env)
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    pdf_path = store.get_lead(lead_id)["pdf_path"]
    assert os.path.exists(pdf_path)
    _save_audit(env, lead_id, brand_observation="The bio link opens an old page and the grid looks quiet.")
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready" and not lead["pdf_path"]
    assert not os.path.exists(pdf_path)


def test_a_lost_race_never_deletes_the_pdf_the_row_points_to(env, monkeypatch):
    lead_id = _queueable(env)
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    pdf_path = store.get_lead(lead_id)["pdf_path"]

    async def bump_meanwhile(html, margin_mm=0):
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("UPDATE outreach_leads SET updated_at = 'changed' WHERE id = ?", (lead_id,))
        conn.commit()
        conn.close()
        return FAKE_PDF  # same bytes, so the same file name as the stored PDF

    monkeypatch.setattr(reporting_report, "render_pdf", bump_meanwhile)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 409
    assert store.get_lead(lead_id)["pdf_path"] == pdf_path
    assert os.path.exists(pdf_path)
    assert env.get(f"/api/outreach/leads/{lead_id}/pdf").status_code == 200


def test_the_audit_of_a_lead_in_its_sequence_is_locked(env):
    lead_id = _queueable(env)
    for status in ("sending_1", "sent_1", "sending_2"):
        store.update_lead(lead_id, status=status)
        r = env.put(f"/api/outreach/leads/{lead_id}/audit", json=_audit())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_in_sequence"
    store.update_lead(lead_id, status="ready")
    assert env.put(f"/api/outreach/leads/{lead_id}/audit", json=_audit()).status_code == 200


def test_read_routes_have_their_own_rate_limiters():
    import inspect
    pairs = (("outreach_meta", "OUTREACH_META_RATE_LIMIT"), ("list_outreach_leads", "OUTREACH_LIST_RATE_LIMIT"),
             ("get_outreach_lead", "OUTREACH_GET_RATE_LIMIT"), ("get_outreach_lead_pdf", "OUTREACH_PDF_RATE_LIMIT"))
    assert len({id(getattr(app_module, name)) for _, name in pairs}) == 4
    for fn, name in pairs:
        assert f"Depends({name})" in inspect.getsource(getattr(app_module, fn))


# ---------------------------------------------------------------- auth

@pytest.mark.parametrize("method,path,body", [
    ("get", "/api/outreach/leads", None),
    ("post", "/api/outreach/leads", {}),
    ("post", "/api/outreach/leads/from-import", {"import_lead_ids": [1]}),
    ("get", "/api/outreach/leads/1", None),
    ("patch", "/api/outreach/leads/1", {}),
    ("post", "/api/outreach/leads/1/archive", {"reason": "agriculture"}),
    ("post", "/api/outreach/leads/1/unarchive", None),
    ("post", "/api/outreach/leads/1/queue", None),
    ("post", "/api/outreach/leads/1/unqueue", None),
    ("get", "/api/outreach/leads/1/pdf", None),
    ("post", "/api/outreach/archive-off-target", {"dry_run": True}),
    ("get", "/api/outreach/meta", None),
])
def test_routes_require_api_key(env, method, path, body):
    from fastapi.testclient import TestClient
    anon = TestClient(app_module.app, raise_server_exceptions=False)
    kwargs = {"json": body} if body is not None else {}
    r = getattr(anon, method)(path, **kwargs)
    assert r.status_code == 401, (path, r.status_code)


# ---------------------------------------------------------------- prep key (Task 14)

def _prep_client(monkeypatch, key="prep-" + "k" * 24):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_module.config, "OUTREACH_PREP_API_KEY", key)
    return TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Key": key})


def test_prep_key_reaches_only_the_seven_routes(env, monkeypatch):
    prep = _prep_client(monkeypatch)
    for path in ("/api/outreach/meta", "/api/sending/status", "/api/outreach/leads"):
        assert prep.get(path).status_code == 200, path
    assert prep.get("/api/outreach/leads/999/audit").status_code == 404
    assert prep.post("/api/outreach/leads/999/queue").status_code in (404, 409)
    for method, path in (("post", "/api/outreach/batches"), ("post", "/api/sending/pause"),
                         ("post", "/api/send"), ("post", "/api/sending/weekly-cap"),
                         ("post", "/api/outreach/followups/run"), ("post", "/api/outreach/leads/1/retry"),
                         ("post", "/api/social/send"), ("get", "/api/outreach/leads/1/pdf"),
                         ("patch", "/api/outreach/leads/1")):
        r = getattr(prep, method)(path)
        assert r.status_code == 403, (path, r.status_code)
        assert r.json()["detail"]["code"] == "prep_key_forbidden"


def test_prep_key_does_not_change_the_main_key(env, monkeypatch):
    _prep_client(monkeypatch)
    assert env.get("/api/outreach/meta").status_code == 200
    assert env.get("/api/outreach/leads/1/pdf").status_code != 403


def test_empty_prep_key_is_disabled(env, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_module.config, "OUTREACH_PREP_API_KEY", "")
    blank = TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Key": ""})
    assert blank.get("/api/outreach/meta").status_code == 401
    wrong = TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Key": "nope"})
    assert wrong.post("/api/outreach/batches").status_code == 401


def test_prep_key_matches_the_routed_path_only(env, monkeypatch):
    prep = _prep_client(monkeypatch)
    for path in ("/api/outreach/batches?x=/api/outreach/meta", "/api/outreach/batches%3F/../meta",
                 "/api/outreach/meta/../batches", "/api/outreach/leads//1/audit",
                 "/api/outreach/batches#/api/outreach/meta", "/api//outreach/batches"):
        r = prep.post(path)
        assert r.status_code in (403, 404, 405, 307), (path, r.status_code)
    assert prep.post("/api/outreach/batches?x=/api/outreach/meta").status_code == 403
    assert prep.get("/api/outreach/meta?x=/api/outreach/batches").status_code == 200


def test_prep_key_equal_to_main_key_is_flagged(env, monkeypatch):
    monkeypatch.setattr(app_module.config, "OUTREACH_PREP_API_KEY", app_module.config.API_KEY)
    r = env.get("/api/sending/status")
    assert r.status_code == 200 and r.json()["prep_key_misconfigured"] is True
    monkeypatch.setattr(app_module.config, "OUTREACH_PREP_API_KEY", "other-" + "z" * 20)
    assert env.get("/api/sending/status").json()["prep_key_misconfigured"] is False
    monkeypatch.setattr(app_module.config, "OUTREACH_PREP_API_KEY", "")
    assert env.get("/api/sending/status").json()["prep_key_misconfigured"] is False


def test_prep_key_can_save_audit_and_screenshot(env, monkeypatch):
    import base64
    from io import BytesIO
    from PIL import Image
    lead = _create(env)
    prep = _prep_client(monkeypatch)
    r = prep.put(f"/api/outreach/leads/{lead['id']}/audit", json=_audit())
    assert r.status_code == 200, r.text
    buf = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    r = prep.post(f"/api/outreach/leads/{lead['id']}/audit/screenshots", json={
        "filename": "a.png", "caption": "bio", "content_base64": base64.b64encode(buf.getvalue()).decode()})
    assert r.status_code == 200, r.text
    assert prep.get(f"/api/outreach/leads/{lead['id']}/audit").status_code == 200
    assert prep.post(f"/api/outreach/leads/{lead['id']}/queue").status_code != 403


def test_delete_removes_a_never_emailed_lead_and_frees_its_address(env):
    first = _create(env, email="a@glow.in", instagram_handle="glow_a")
    _save_audit(env, first["id"])
    r = env.delete(f"/api/outreach/leads/{first['id']}")
    assert r.status_code == 200 and r.json() == {"deleted": first["id"]}
    assert env.get(f"/api/outreach/leads/{first['id']}").status_code == 404
    assert _rows("outreach_audits") == 0
    again = env.post("/api/outreach/leads", json=_payload(email="a@glow.in", instagram_handle="glow_a"))
    assert again.status_code == 200


def test_delete_refuses_a_lead_that_was_emailed(env):
    lead = _create(env, email="b@glow.in", instagram_handle="glow_b")
    store.update_lead(lead["id"], status="sent_1", touch1_sent_at="2026-11-20 10:00:00")
    r = env.delete(f"/api/outreach/leads/{lead['id']}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_was_emailed"
    assert env.get(f"/api/outreach/leads/{lead['id']}").status_code == 200


def test_send_anyway_lets_a_low_fit_lead_through_the_fit_rules_only(env):
    lead = _create(env, email="o@glow.in", instagram_handle="glow_o", industry="d2c_ecommerce")
    _save_audit(env, lead["id"])
    store.update_lead(lead["id"], industry=None, revenue_band="over_50cr")
    blocked = _blockers(env, lead["id"])
    assert "industry" in blocked and "Too big" in blocked
    assert env.patch(f"/api/outreach/leads/{lead['id']}", json={"allow_override": True}).status_code == 200
    assert env.post(f"/api/outreach/leads/{lead['id']}/queue").status_code == 200
    queued = store.get_lead(lead["id"])
    assert queued["status"] == "queued" and "gap like this" in queued["body_1"]


def test_send_anyway_never_skips_the_safety_rules(env):
    lead = _create(env, email="s@glow.in", instagram_handle="glow_s")
    _save_audit(env, lead["id"])
    env.patch(f"/api/outreach/leads/{lead['id']}", json={"allow_override": True})
    db.add_suppression("s@glow.in")
    assert "suppression list" in _blockers(env, lead["id"])
