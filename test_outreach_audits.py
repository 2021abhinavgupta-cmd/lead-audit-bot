"""Assisted audit intake (D5, Task 5): hand written audits posted through the
authenticated API, the copy rules they must pass, screenshots, and the long
client PDF taking each finding's own why/fix text."""
import base64
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

import app as app_module
import test_social_pdf
from import_test_support import use_temp_db
from outreach import audits, rules, store
from reporting import social_pdf
from storage import db

ROOT = os.path.dirname(os.path.abspath(__file__))
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    shots = tmp_path / "screenshots"
    shots.mkdir()
    monkeypatch.setattr(audits, "SCREENSHOTS_DIR", str(shots))
    return shots


def _lead(**over) -> int:
    fields = {
        "company": "Glow Co", "email": "founder@glowco.in", "instagram_handle": "glowco",
        "industry": "d2c_ecommerce", "geography": "india", "sells_d2c": True, "brand_visible": True,
    }
    fields.update(over)
    return store.create_lead(fields)


def _payload(**over) -> dict:
    p = {
        "auditor": "Claude",
        "audited_on": "2026-11-17",
        "brand_observation": "The bio link still opens the Diwali gift page, and the contact line is cut off.",
        "stat_choice": "",
        "numbers": {
            "followers": 12400, "following": 310, "posts_count": 486, "posts_last_30_days": 2,
            "median_likes": 85, "median_comments": 4, "last_post_date": "2026-10-13",
            "other": [{"label": "days since last post", "value": "35"}],
        },
        "findings": [
            {"severity": "high", "label": "Bio link still opens the Diwali gift page",
             "detail": "Tapping the link in the bio lands on last season's gift page.",
             "why": "People who tap the link want the current range and find an old offer.",
             "fix": "Point the link at the current collection page."},
            {"severity": "medium", "label": "35 day posting gap",
             "detail": "The last post went up 35 days before this audit.",
             "why": "", "fix": ""},
            {"severity": "low", "label": "Another account's reel in the grid",
             "detail": "A reel from a different account sits in the main grid.",
             "why": "Visitors may not know whose page they are on.",
             "fix": "Remove it from the grid or pin your own reels above it."},
        ],
    }
    p.update(over)
    return p


def _finding(**over) -> dict:
    f = {"severity": "low", "label": "Bio is short", "detail": "The bio has one line.", "why": "", "fix": ""}
    f.update(over)
    return f


def _validate(payload, lead_id):
    return audits.validate_manual_audit(payload, lead=store.get_lead(lead_id))


# ---------------------------------------------------------------- migration

def test_v20_migration_creates_outreach_audits_and_is_rerunnable(env):
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 20
        cols = {r[1] for r in conn.execute("PRAGMA table_info(outreach_audits)")}
        assert {"id", "lead_id", "source", "auditor", "audited_on", "brand_observation", "findings_json",
                "numbers_json", "screenshots_json", "stat_choice", "created_at", "updated_at"} <= cols
        conn.execute("INSERT INTO outreach_audits (lead_id, source) VALUES (1, 'manual')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO outreach_audits (lead_id, source) VALUES (1, 'manual')")
        conn.execute("PRAGMA user_version = 19")
        conn.commit()
    finally:
        conn.close()
    db.init_db()  # an interrupted v20 finishes on rerun
    conn = sqlite3.connect(db.DB_PATH)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 20
        assert conn.execute("SELECT COUNT(*) FROM outreach_audits").fetchone()[0] == 1
    finally:
        conn.close()


# ---------------------------------------------------------------- validation and save

def test_valid_manual_audit_saves_and_is_effective(env):
    lead_id = _lead(auto_snapshot={"profile": {"analyzed": True, "followers": 9000, "activity_known": True,
                                               "posts_last_30_days": 9},
                                   "issues": [{"severity": "low", "label": "Thin or empty bio", "detail": "x"}]})
    clean, problems = _validate(_payload(stat_choice="last_post"), lead_id)
    assert problems == []
    assert clean["source"] == "manual" and len(clean["findings"]) == 3
    assert clean["stat_choice"] == "last_post"
    assert clean["numbers"]["followers"] == 12400 and clean["numbers"]["last_post_date"] == "2026-10-13"

    # before the manual audit, the effective audit is the automatic snapshot
    before = audits.effective_audit(lead_id)
    assert before["source"] == "auto" and before["findings"][0]["label"] == "Thin or empty bio"

    saved = audits.save_manual_audit(lead_id, clean, auditor="Claude")
    assert saved["source"] == "manual" and saved["auditor"] == "Claude"
    got = audits.get_audits(lead_id)
    assert got["manual"]["brand_observation"] == clean["brand_observation"]
    assert got["effective"]["source"] == "manual"
    assert got["effective"]["findings"][0]["why"].startswith("People who tap")
    assert audits.effective_audit(lead_id)["numbers"]["followers"] == 12400
    # the recorded numbers now drive the score (12,400 followers, 2 posts in 30 days)
    lead = store.get_lead(lead_id)
    assert lead["score_json"]["criteria"]["followers_in_range"] is True
    assert lead["score_json"]["criteria"]["posts_regularly"] is False
    assert lead["score"] == 4

    # an edit overwrites the one manual row
    clean2, _ = _validate(_payload(brand_observation="The grid has gone quiet since October."), lead_id)
    audits.save_manual_audit(lead_id, clean2, auditor="Claude")
    conn = sqlite3.connect(db.DB_PATH)
    n = conn.execute("SELECT COUNT(*) FROM outreach_audits WHERE lead_id = ? AND source = 'manual'",
                     (lead_id,)).fetchone()[0]
    conn.close()
    assert n == 1
    assert audits.get_audits(lead_id)["manual"]["brand_observation"].startswith("The grid")


def test_auto_audit_is_stored_in_the_same_shape(env):
    lead_id = _lead()
    audits.save_auto_audit(lead_id, {"profile": {"analyzed": True, "followers": 7000},
                                     "issues": [{"severity": "high", "label": "Link in bio is broken",
                                                 "detail": "It fails."}]})
    got = audits.get_audits(lead_id)
    assert got["manual"] is None and got["auto"]["source"] == "auto"
    assert got["effective"]["findings"] == [{"severity": "high", "label": "Link in bio is broken",
                                             "detail": "It fails.", "why": "", "fix": ""}]
    assert got["effective"]["numbers"]["followers"] == 7000
    assert audits.effective_audit(_lead(instagram_handle="other")) is None


@pytest.mark.parametrize("dash", ["-", "‐", "‑", "‒", "–", "—", "―", "−"])
@pytest.mark.parametrize("field", ["brand_observation", "label", "detail", "why", "fix"])
def test_dash_anywhere_is_refused(env, dash, field):
    lead_id = _lead()
    text = f"The bio link {dash} still old"
    if field == "brand_observation":
        payload = _payload(brand_observation=text)
    else:
        payload = _payload(findings=[_finding(**{field: text})])
    clean, problems = _validate(payload, lead_id)
    assert problems and any("dash" in p for p in problems), problems
    assert rules.has_dash(text)


def test_number_not_recorded_is_refused(env):
    lead_id = _lead()
    p = _payload(numbers={"followers": 12400}, findings=[_finding(detail="The page posts 3 times a week.")])
    _, problems = _validate(p, lead_id)
    assert any("3" in x and "record" in x for x in problems), problems
    p = _payload(numbers={"followers": 12400}, brand_observation="The page posts 3 times a week.",
                 findings=[_finding()])
    _, problems = _validate(p, lead_id)
    assert any("brand_observation" in x and "3" in x for x in problems), problems
    # recording it makes the same text pass
    p = _payload(numbers={"followers": 12400, "other": [{"label": "posts a week", "value": "3"}]},
                 brand_observation="The page posts 3 times a week.", findings=[_finding()])
    assert _validate(p, lead_id)[1] == []


def test_recorded_numbers_pass_in_comma_and_k_forms(env):
    lead_id = _lead()
    for text in ("The page has 12,400 followers.", "The page has 12.4K followers.",
                 "The page has 12400 followers.", "The page has 12k followers."):
        p = _payload(numbers={"followers": 12400}, brand_observation=text, findings=[_finding()])
        assert _validate(p, lead_id)[1] == [], text
    assert rules.numbers_in("12,400 and 12.4K and 1,24,000 and 4.5") == {"12400", "124000", "4.5"}
    assert "12400" in rules.allowed_numbers({"followers": 12400}, brand="", handle="")


def test_brand_and_handle_digits_are_allowed(env):
    lead_id = _lead(company="Studio 54", instagram_handle="studio54_9")
    p = _payload(numbers={}, brand_observation="Studio 54 and studio54_9 post rarely.", findings=[_finding()])
    assert _validate(p, lead_id)[1] == []
    assert {"54", "9"} <= rules.allowed_numbers({}, brand="Studio 54", handle="studio54_9")


@pytest.mark.parametrize("text", ["Reels get 3x more reach", "That is below the industry average.",
                                  "We promise guaranteed results.", "Likes are low on average.",
                                  "A clear ROI story", "Below the benchmark for the category.",
                                  "Click here to see the shop.", "Their pricing is hidden."])
def test_benchmark_and_banned_phrases_refused(env, text):
    lead_id = _lead()
    p = _payload(numbers={"followers": 3}, brand_observation=text, findings=[_finding(fix=text)])
    _, problems = _validate(p, lead_id)
    assert any("brand_observation" in x for x in problems), problems
    assert any("findings[1].fix" in x for x in problems), problems


def test_emoji_and_full_service_agency_refused(env):
    lead_id = _lead()
    _, problems = _validate(_payload(brand_observation="Lovely grid \U0001F600"), lead_id)
    assert any("emoji" in x for x in problems)
    _, problems = _validate(_payload(findings=[_finding(fix="Hire a full service agency.")]), lead_id)
    assert any("full service agency" in x for x in problems)


def test_observation_over_35_words_refused(env):
    lead_id = _lead()
    ok = " ".join(["word"] * 35)
    assert _validate(_payload(brand_observation=ok), lead_id)[1] == []
    _, problems = _validate(_payload(brand_observation=ok + " more"), lead_id)
    assert any("35 words" in x for x in problems), problems


def test_more_than_8_findings_refused(env):
    lead_id = _lead()
    assert _validate(_payload(findings=[_finding()] * 8), lead_id)[1] == []
    clean, problems = _validate(_payload(findings=[_finding()] * 9), lead_id)
    assert any("8 findings" in x for x in problems), problems
    _, problems = _validate(_payload(findings=[]), lead_id)
    assert any("1 to 8 findings" in x for x in problems), problems


def test_shape_problems_are_listed_not_raised(env):
    lead_id = _lead()
    bad = _payload(audited_on="yesterday", findings=[_finding(severity="urgent", label="x" * 121)],
                   numbers={"followers": -1})
    clean, problems = _validate(bad, lead_id)
    assert clean is None
    assert any("audited_on" in x for x in problems)
    assert any("severity" in x for x in problems)
    assert any("label" in x for x in problems)
    assert any("followers" in x for x in problems)
    # a stat the recorded numbers cannot support, and a last post after the audit day
    _, problems = _validate(_payload(stat_choice="last_post", numbers={"followers": 5}), lead_id)
    assert any("stat_choice" in x for x in problems)
    _, problems = _validate(_payload(stat_choice="", numbers={"last_post_date": "2026-12-01"}), lead_id)
    assert any("last_post_date" in x for x in problems)


# ---------------------------------------------------------------- routes

def _client():
    """A client that sends the configured API key (the machine's .env may set one)."""
    return TestClient(app_module.app, raise_server_exceptions=False,
                      headers={"X-API-Key": app_module.config.API_KEY or "dp"})


def test_put_audit_requires_api_key_and_returns_422_with_problems_without_saving(env, monkeypatch):
    monkeypatch.setattr(app_module.config, "API_KEY", "secret")
    lead_id = _lead()
    url = f"/api/outreach/leads/{lead_id}/audit"
    c = TestClient(app_module.app, raise_server_exceptions=False)  # no key by default
    assert c.put(url, json=_payload()).status_code == 401
    assert c.put(url, json=_payload(), headers={"X-API-Key": "wrong"}).status_code == 401
    assert c.get(url).status_code == 401

    bad = _payload(brand_observation="Reels get 3x more reach - honestly.")
    r = c.put(url, json=bad, headers={"X-API-Key": "secret"})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["code"] == "audit_rules" and detail["message"]
    assert any("dash" in p for p in detail["problems"]) and any("3x" in p for p in detail["problems"])
    assert audits.get_audits(lead_id)["manual"] is None

    r = c.put(url, json=_payload(), headers={"X-API-Key": "secret"})
    assert r.status_code == 200, r.text
    assert r.json()["audit"]["source"] == "manual"
    r = c.get(url, headers={"X-API-Key": "secret"})
    assert r.status_code == 200 and r.json()["effective"]["source"] == "manual"
    assert c.put("/api/outreach/leads/99999/audit", json=_payload(),
                 headers={"X-API-Key": "secret"}).status_code == 404


def test_editing_audit_unqueues_lead(env):
    lead_id = _lead()
    store.update_lead(lead_id, status="queued", subject_1="Glow Co, one thing I noticed", body_1="Hi",
                      variant_1="outreach-d1-india", pdf_path="x.pdf", pdf_sha256="ab" * 32,
                      queued_at="2026-11-17 10:00:00")
    r = _client().put(f"/api/outreach/leads/{lead_id}/audit", json=_payload())
    assert r.status_code == 200 and r.json()["unqueued"] is True
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready"
    assert lead["subject_1"] is None and lead["body_1"] is None
    assert lead["pdf_path"] is None and lead["pdf_sha256"] is None
    # a lead already in its sequence is left alone
    store.update_lead(lead_id, status="sent_1", subject_1="s", body_1="b")
    r = _client().put(f"/api/outreach/leads/{lead_id}/audit", json=_payload())
    assert r.status_code == 200 and r.json()["unqueued"] is False
    assert store.get_lead(lead_id)["status"] == "sent_1" and store.get_lead(lead_id)["body_1"] == "b"


# ---------------------------------------------------------------- screenshots

def _save_audit(lead_id):
    clean, problems = _validate(_payload(), lead_id)
    assert problems == []
    audits.save_manual_audit(lead_id, clean, auditor="Claude")


def test_screenshot_upload_png_and_jpeg_only_and_size_capped(env):
    lead_id = _lead()
    with pytest.raises(LookupError):  # the audit comes first
        audits.save_screenshot(lead_id, "a.png", PNG, caption="", finding=None)
    _save_audit(lead_id)

    shot = audits.save_screenshot(lead_id, "../../evil.png", PNG, caption="Bio link", finding=1)
    folder = os.path.realpath(os.path.join(str(env), "outreach", str(lead_id)))
    assert shot["file"].endswith(".png") and len(shot["file"]) == 16 + 4
    path = audits.screenshot_path(lead_id, shot["file"])
    assert os.path.dirname(os.path.realpath(path)) == folder
    assert not os.path.exists(os.path.join(str(env), "evil.png"))

    # a .png name with JPEG bytes is stored by its real type
    jpg = audits.save_screenshot(lead_id, "photo.png", JPEG, caption="", finding=None)
    assert jpg["file"].endswith(".jpg")

    for bad in (b"GIF89a" + b"\x00" * 20, b"<svg></svg>", b"", b"\x89PNG"):
        with pytest.raises(ValueError):
            audits.save_screenshot(lead_id, "x.png", bad, caption="", finding=None)
    with pytest.raises(ValueError):
        audits.save_screenshot(lead_id, "big.png", PNG + b"\x00" * (5 * 1024 * 1024 + 1 - len(PNG)),
                               caption="", finding=None)
    ok_big = PNG + b"\x01" * (5 * 1024 * 1024 - len(PNG))
    assert audits.save_screenshot(lead_id, "max.png", ok_big, caption="", finding=None)["file"]
    with pytest.raises(ValueError):  # finding 4 does not exist (3 findings)
        audits.save_screenshot(lead_id, "a.png", PNG + b"\x02", caption="", finding=4)

    files = [s["file"] for s in audits.get_audits(lead_id)["manual"]["screenshots"]]
    assert files == [shot["file"], jpg["file"], audits.get_audits(lead_id)["manual"]["screenshots"][2]["file"]]
    assert sorted(os.listdir(folder)) == sorted(files)

    # the route: base64 JSON, the same rules
    url = f"/api/outreach/leads/{lead_id}/audit/screenshots"
    c = _client()
    r = c.post(url, json={"filename": "a.jpeg", "caption": "Grid", "finding": 2,
                          "content_base64": "data:image/png;base64," + base64.b64encode(PNG + b"\x03").decode()})
    assert r.status_code == 200, r.text
    assert r.json()["screenshot"]["file"].endswith(".png")
    r = c.post(url, json={"filename": "a.gif", "content_base64": base64.b64encode(b"GIF89a....").decode()})
    assert r.status_code == 422 and r.json()["detail"]["problems"]
    r = c.post(url, json={"filename": "a.png", "content_base64": "not base64!!"})
    assert r.status_code == 422
    other = _lead(instagram_handle="noaudit")
    r = c.post(f"/api/outreach/leads/{other}/audit/screenshots",
               json={"filename": "a.png", "content_base64": base64.b64encode(PNG).decode()})
    assert r.status_code == 409


def test_screenshot_get_rejects_unknown_name(env):
    lead_id = _lead()
    _save_audit(lead_id)
    shot = audits.save_screenshot(lead_id, "a.png", PNG, caption="", finding=None)
    c = _client()
    base = f"/api/outreach/leads/{lead_id}/audit/screenshots/"
    r = c.get(base + shot["file"])
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    for name in ("0123456789abcdef.png", "..%2F..%2Fdatabase.sqlite", "a.png", shot["file"].upper()):
        assert c.get(base + name).status_code == 404, name
    assert audits.screenshot_path(lead_id, "../" + shot["file"]) is None
    # another lead cannot read this lead's file by name
    other = _lead(instagram_handle="other")
    assert c.get(f"/api/outreach/leads/{other}/audit/screenshots/{shot['file']}").status_code == 404
    # and the public /screenshots mount never serves outreach audit files,
    # while the other screenshots in the same folder stay public
    from starlette.applications import Starlette
    from starlette.routing import Mount
    (env / "public.jpg").write_bytes(JPEG)
    public = TestClient(Starlette(routes=[
        Mount("/screenshots", app=app_module._PublicScreenshots(directory=str(env)))]))
    assert public.get("/screenshots/public.jpg").status_code == 200
    for path in (f"/screenshots/outreach/{lead_id}/{shot['file']}",
                 f"/screenshots/outreach/../outreach/{lead_id}/{shot['file']}",
                 f"/screenshots/OUTREACH/{lead_id}/{shot['file']}",
                 f"/screenshots/outreach/{lead_id}"):
        assert public.get(path).status_code == 404, path
    assert app_module.app.url_path_for("screenshots", path="/x") == "/screenshots/x"


def test_audit_routes_are_rate_limited():
    for dep in (app_module.OUTREACH_AUDIT_PUT_RATE_LIMIT, app_module.OUTREACH_AUDIT_GET_RATE_LIMIT,
                app_module.OUTREACH_SHOT_POST_RATE_LIMIT, app_module.OUTREACH_SHOT_GET_RATE_LIMIT):
        assert callable(dep)


# ---------------------------------------------------------------- long PDF

def test_long_pdf_uses_manual_why_and_fix_escaped():
    issue = {"severity": "high", "label": "Reels stopped in March", "detail": "No reel since then.",
             "why": "<b>x</b> why text", "fix": "fix text"}
    html = social_pdf.build_long_html(test_social_pdf.body("long", issues=[issue]))
    assert "&lt;b&gt;x&lt;/b&gt; why text" in html and "<b>x</b>" not in html
    assert "fix text" in html
    assert social_pdf.GENERIC_WHY not in html and social_pdf.GENERIC_FIX not in html
    # the closing page's top three also use the manual fix
    closing = html.split('<section class="page')[-1]
    assert "fix text" in closing
    test_social_pdf.assert_no_internal_material(html)


def test_social_pdf_route_accepts_why_and_fix(monkeypatch):
    seen = {}

    async def fake_render(html, margin_mm=0):
        seen["html"] = html
        return b"%PDF-1.4 fake"

    monkeypatch.setattr(app_module.reporting_report, "render_pdf", fake_render)
    app_module.app.dependency_overrides[app_module.SOCIAL_PDF_RATE_LIMIT] = lambda: None
    try:
        issue = {"severity": "high", "label": "Reels stopped in March", "detail": "d",
                 "why": "own why", "fix": "own fix"}
        b = test_social_pdf.body("long", issues=[issue])
        r = TestClient(app_module.app).post("/api/social-pdf", json=b, headers=test_social_pdf._H)
        assert r.status_code == 200
        assert "own why" in seen["html"] and "own fix" in seen["html"]
        too_long = dict(issue, why="x" * 1001)
        r = TestClient(app_module.app).post("/api/social-pdf", json=test_social_pdf.body("long", issues=[too_long]),
                                            headers=test_social_pdf._H)
        assert r.status_code == 422
    finally:
        app_module.app.dependency_overrides.pop(app_module.SOCIAL_PDF_RATE_LIMIT, None)


def _expected(name):
    with open(os.path.join(ROOT, "test_fixtures", name), encoding="utf-8") as fh:
        return fh.read().replace("\r\n", "\n")


def test_long_pdf_without_manual_text_is_byte_identical_to_before():
    # Fixtures rendered from the code as it was before Task 5 (same inputs).
    html = social_pdf.build_long_html(test_social_pdf.body("long"), sender_name="Kshitij Gupta",
                                      sender_email="hello@outreach.example", start_page=3)
    assert html == _expected("social_long_pdf_expected.html")
    blank = [dict(i, why="", fix="  ") for i in test_social_pdf.ISSUES]
    html = social_pdf.build_long_html(test_social_pdf.body("long", issues=blank), sender_name="Kshitij Gupta",
                                      sender_email="hello@outreach.example", start_page=3)
    assert html == _expected("social_long_pdf_expected.html")
    assert social_pdf.build_long_html(test_social_pdf.body("long", issues=[])) == \
        _expected("social_long_pdf_expected_empty.html")
