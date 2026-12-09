"""Assisted audit intake (D5, Task 5): hand written audits posted through the
authenticated API, the copy rules they must pass, screenshots, and the long
client PDF taking each finding's own why/fix text."""
import base64
import importlib.util
import os
import sqlite3
from datetime import date, datetime, timedelta
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app as app_module
import test_social_pdf
from import_test_support import use_temp_db
from outreach import audits, rules, store
from reporting import social_pdf
from storage import db

ROOT = os.path.dirname(os.path.abspath(__file__))
# The audit date rules use the IST date (audits.IST), not the machine's.
TODAY = datetime.now(audits.IST).date()
LAST_POST = TODAY - timedelta(days=35)


def _image(fmt: str, color=(200, 30, 30), size=(8, 6), mode="RGB") -> bytes:
    buf = BytesIO()
    Image.new(mode, size, color if mode == "RGB" else 0).save(buf, format=fmt)
    return buf.getvalue()


PNG = _image("PNG")
JPEG = _image("JPEG", (10, 120, 200))


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    shots = tmp_path / "outreach_shots"
    monkeypatch.setattr(audits, "SHOTS_DIR", str(shots))
    monkeypatch.setattr(audits, "LEGACY_SHOTS_DIR", str(tmp_path / "screenshots" / "outreach"))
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
        "audited_on": TODAY.isoformat(),
        "brand_observation": "The bio link still opens the Diwali gift page, and the contact line is cut off.",
        "stat_choice": "",
        "numbers": {
            "followers": 12400, "following": 310, "posts_count": 486, "posts_last_30_days": 2,
            "median_likes": 85, "median_comments": 4, "last_post_date": LAST_POST.isoformat(),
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


def _problems_for(text, lead_id, numbers=None, field="brand_observation"):
    numbers = {"followers": 12400} if numbers is None else numbers
    if field == "brand_observation":
        p = _payload(numbers=numbers, brand_observation=text, findings=[_finding()])
    else:
        p = _payload(numbers=numbers, findings=[_finding(**{field: text})])
    return _validate(p, lead_id)[1]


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
    clean, problems = _validate(_payload(stat_choice="last_post", source="manual"), lead_id)
    assert problems == []
    assert clean["source"] == "manual" and len(clean["findings"]) == 3
    assert clean["stat_choice"] == "last_post"
    assert clean["numbers"]["followers"] == 12400 and clean["numbers"]["last_post_date"] == LAST_POST.isoformat()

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


DASH_CHARS = ["-", "\N{HYPHEN}", "\N{NON-BREAKING HYPHEN}", "\N{FIGURE DASH}", "\N{EN DASH}", "\N{EM DASH}",
              "\N{HORIZONTAL BAR}", "\N{MINUS SIGN}", "\N{SOFT HYPHEN}", "\N{FULLWIDTH HYPHEN-MINUS}",
              "\N{SMALL HYPHEN-MINUS}", "\N{TWO-EM DASH}", "\N{WAVE DASH}"]


@pytest.mark.parametrize("dash", DASH_CHARS)
@pytest.mark.parametrize("field", ["brand_observation", "label", "detail", "why", "fix"])
def test_dash_anywhere_is_refused(env, dash, field):
    lead_id = _lead()
    text = f"The bio link {dash} still old"
    problems = _problems_for(text, lead_id, field=field)
    assert any("dash" in p for p in problems), problems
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


def test_recorded_date_parts_do_not_unlock_bare_numbers(env):
    lead_id = _lead()
    numbers = {"followers": 12400, "last_post_date": "2026-03-05"}
    problems = _problems_for("The page posts 3 times a week.", lead_id, numbers)
    assert any("number 3 was not recorded" in x for x in problems), problems
    assert any("number 5 " in x for x in _problems_for("It has 5 reels.", lead_id, numbers))
    # the date written as a date is fine, and so is the year on its own
    for text in ("The last post went up on 5 March.", "The last post went up on March 5th, 2026.",
                 "The last post went up on 5/3/2026.", "The last post went up on 2026/03/05.",
                 "The last post went up on 5 Mar 2026.", "Nothing new since 2026 began."):
        assert _problems_for(text, lead_id, numbers) == [], text
    # another date is not
    assert _problems_for("The last post went up on 6 March.", lead_id, numbers)
    assert "3" not in rules.allowed_numbers(numbers, brand="", handle="")
    assert "5" not in rules.allowed_numbers(numbers, brand="", handle="")


def test_recorded_numbers_pass_in_comma_and_k_forms(env):
    lead_id = _lead()
    for text in ("The page has 12,400 followers.", "The page has 12.4K followers.",
                 "The page has 12400 followers.", "The page has 12k followers."):
        assert _problems_for(text, lead_id) == [], text
    # an abbreviation is fine, the same rounded value written out is not
    assert any("12000" in x for x in _problems_for("The page has 12,000 followers.", lead_id))
    assert rules.numbers_in("12,400 and 12.4K and 1,24,000 and 4.5") == {"12400", "124000", "4.5"}
    assert "12400" in rules.allowed_numbers({"followers": 12400}, brand="", handle="")


@pytest.mark.parametrize("text,number", [("Prices start at rs.500 here.", "500"), ("Typical likes,40 a post.", "40"),
                                         ("About 7.5 posts.", "7.5")])
def test_numbers_right_after_punctuation_are_checked(env, text, number):
    problems = _problems_for(text, _lead())
    assert any(f"number {number} " in x for x in problems), problems


@pytest.mark.parametrize("word,value", [("three", 3), ("twice", 2), ("thrice", 3), ("dozen", 12),
                                        ("twenty", 20), ("hundreds", 100), ("lakh", 100000), ("crore", 10000000),
                                        ("zero", 0), ("billion", 1_000_000_000), ("half", 0.5),
                                        ("couple", 2), ("double", 2), ("triple", 3), ("threefold", 3),
                                        ("tenfold", 10), ("Twofold", 2)])
def test_number_words_need_a_recorded_number(env, word, value):
    lead_id = _lead()
    text = f"The page posted {word} in a month."
    problems = _problems_for(text, lead_id)
    assert any(f"'{word.lower()}'" in x for x in problems), problems
    numbers = {"followers": 12400, "other": [{"label": "count", "value": str(value)}]}
    assert _problems_for(text, lead_id, numbers) == []
    assert _problems_for("One thing stands out.", lead_id) == []


def test_fold_needs_a_number_word_in_front():
    assert rules.number_problems("The grid is a manifold of styles, like scaffold.", set()) == []


@pytest.mark.parametrize("char", ["\N{BRAILLE PATTERN BLANK}", "\N{HANGUL FILLER}", "\N{HANGUL CHOSEONG FILLER}",
                                  "\N{HANGUL JUNGSEONG FILLER}", "\N{HALFWIDTH HANGUL FILLER}",
                                  "\N{COMBINING GRAPHEME JOINER}", "\N{VARIATION SELECTOR-1}",
                                  "\N{VARIATION SELECTOR-16}", "\N{MONGOLIAN FREE VARIATION SELECTOR ONE}",
                                  "\N{KHMER VOWEL INHERENT AQ}", "\N{TAG LATIN SMALL LETTER A}",
                                  "\N{VARIATION SELECTOR-17}", "\U000E0FFF"])
def test_default_ignorable_and_blank_lookalikes_are_hidden(env, char):
    text = f"Bio{char}link"
    assert rules.hidden_chars(text) == [f"U+{ord(char):04X}"]
    assert rules.normalise(text) == "Biolink"
    problems = _problems_for(f"The bio{char} link is old.", _lead())
    assert any("hidden characters" in x for x in problems), problems
    lead_id = _lead()
    clean, _ = _validate(_payload(brand_observation=f"The bio{char} link is old."), lead_id)
    assert clean is None


def test_emoji_found_after_normalising():
    assert rules.has_emoji("Next \N{HALFWIDTH RIGHTWARDS ARROW} here")
    assert any("emoji" in p for p in rules.text_problems("Next \N{HALFWIDTH BLACK SQUARE} here",
                                                         field="t", allowed=set()))


@pytest.mark.parametrize("text", ["Reels\N{SUPERSCRIPT TWO} work.", "See \N{CIRCLED DIGIT ONE} below.",
                                  "Half \N{VULGAR FRACTION ONE HALF} done."])
def test_unusual_digits_are_refused(env, text):
    problems = _problems_for(text, _lead(), {"followers": 12400, "other": [{"label": "n", "value": "2"},
                                                                          {"label": "n", "value": "1"}]})
    assert any("unusual digit" in x for x in problems), problems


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


@pytest.mark.parametrize("text,expect", [
    ("Reels get 3\N{NO-BREAK SPACE}x more reach", "claim"),
    ("Reels get 3\nx more reach", "claim"),
    ("Reels get 3  x more reach", "claim"),
    ("We offer guar\N{ZERO WIDTH SPACE}anteed results", "hidden"),
    ("We offer guar\N{ZERO WIDTH SPACE}anteed results", "claim"),
    ("We offer guar\N{ZERO WIDTH NON-JOINER}antee", "hidden"),
    ("We offer guar\N{ZERO WIDTH JOINER}antee", "hidden"),
    ("We offer guar\N{WORD JOINER}antee", "hidden"),
    ("Below the bench\N{SOFT HYPHEN}mark", "hidden"),
    ("Text \N{RIGHT-TO-LEFT OVERRIDE}reversed", "hidden"),
    ("Reels get \N{FULLWIDTH DIGIT THREE}\N{FULLWIDTH LATIN SMALL LETTER X} more reach", "claim"),
    ("Reels get 3\N{CYRILLIC SMALL LETTER HA} more reach", "claim"),
    ("Reels get 3\N{CYRILLIC SMALL LETTER HA} more reach", "mixes"),
    ("A gu\N{CYRILLIC SMALL LETTER A}rantee", "mixes"),
    ("A gu\N{CYRILLIC SMALL LETTER A}rantee", "claim"),
    ("Clear R\N{GREEK CAPITAL LETTER OMICRON}I", "claim"),
    ("Our \N{FULLWIDTH LATIN SMALL LETTER P}ricing", "pricing"),
    ("Grid \N{BLACK RIGHT-POINTING TRIANGLE} here", "emoji"),
    ("Arrow \N{RIGHTWARDS ARROW} here", "emoji"),
    ("Clock \N{WATCH} here", "emoji"),
    ("Square \N{BLACK SMALL SQUARE} here", "emoji"),
    ("Bang \N{DOUBLE EXCLAMATION MARK} here", "emoji"),
])
def test_unicode_tricks_do_not_bypass_the_rules(env, text, expect):
    problems = _problems_for(text, _lead(), {"followers": 3})
    words = {"claim": "claim", "hidden": "hidden characters", "mixes": "mixes Cyrillic",
             "pricing": "pricing", "emoji": "emoji"}
    assert any(words[expect] in x for x in problems), problems


def test_stored_text_is_the_normalised_text(env):
    lead_id = _lead()
    raw = "The bio\N{NO-BREAK SPACE}link   still\nopens the old page."
    clean, problems = _validate(_payload(brand_observation=raw), lead_id)
    assert problems == []
    assert clean["brand_observation"] == "The bio link still opens the old page."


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
    # whitespace tricks do not change the count
    glued = "\N{NO-BREAK SPACE}".join(["word"] * 36)
    _, problems = _validate(_payload(brand_observation=glued), lead_id)
    assert any("36 words" in x for x in problems), problems


def test_more_than_8_findings_refused(env):
    lead_id = _lead()
    assert _validate(_payload(findings=[_finding()] * 8), lead_id)[1] == []
    clean, problems = _validate(_payload(findings=[_finding()] * 9), lead_id)
    assert any("8 findings" in x for x in problems), problems
    _, problems = _validate(_payload(findings=[]), lead_id)
    assert any("1 to 8 findings" in x for x in problems), problems


def test_finding_label_over_10_words_refused(env):
    lead_id = _lead()
    ten = " ".join(["Bio"] * 10)
    assert _validate(_payload(findings=[_finding(label=ten)]), lead_id)[1] == []
    clean, problems = _validate(_payload(findings=[_finding(label=ten + " link")]), lead_id)
    assert clean is None
    assert any("findings[1].label" in x and "10 words" in x for x in problems), problems
    # glued with a no break space still counts as separate words
    glued = "\N{NO-BREAK SPACE}".join(["Bio"] * 11)
    _, problems = _validate(_payload(findings=[_finding(label=glued)]), lead_id)
    assert any("10 words" in x for x in problems), problems
    r = _client().put(f"/api/outreach/leads/{lead_id}/audit", json=_payload(
        findings=[_finding(label=ten + " link")]))
    assert r.status_code == 422, r.text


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
    future = (TODAY + timedelta(days=3)).isoformat()
    _, problems = _validate(_payload(stat_choice="", numbers={"last_post_date": future}), lead_id)
    assert any("last_post_date" in x for x in problems)


def test_future_audit_date_huge_numbers_and_misspelled_keys_refused(env):
    lead_id = _lead()
    _, problems = _validate(_payload(audited_on=(TODAY + timedelta(days=2)).isoformat()), lead_id)
    assert any("audited_on" in x and "future" in x for x in problems), problems
    _, problems = _validate(_payload(numbers={"followers": 10 ** 9 + 1}), lead_id)
    assert any("followers" in x for x in problems), problems
    assert _validate(_payload(numbers=dict(_payload()["numbers"], followers=10 ** 9)), lead_id)[1] == []
    _, problems = _validate(_payload(brand_obsevation="typo"), lead_id)
    assert any("brand_obsevation" in x for x in problems), problems
    _, problems = _validate(_payload(numbers={"folowers": 5}), lead_id)
    assert any("folowers" in x for x in problems), problems
    _, problems = _validate(_payload(findings=[_finding(sevrity="low")]), lead_id)
    assert any("sevrity" in x for x in problems), problems
    _, problems = _validate(_payload(source="auto"), lead_id)
    assert any("source" in x for x in problems), problems


def test_hidden_only_text_is_empty(env):
    _, problems = _validate(_payload(brand_observation="\N{ZERO WIDTH SPACE}\N{ZERO WIDTH SPACE}"), _lead())
    assert any("brand_observation: empty" in x for x in problems), problems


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
                      queued_at="2026-11-17 10:00:00", batch_id=7)
    r = _client().put(f"/api/outreach/leads/{lead_id}/audit", json=_payload())
    assert r.status_code == 200 and r.json()["unqueued"] is True
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready"
    assert lead["subject_1"] is None and lead["body_1"] is None
    assert lead["pdf_path"] is None and lead["pdf_sha256"] is None
    assert lead["batch_id"] is None and lead["queued_at"] is None
    # a lead already in its sequence is left alone: its audit is locked (Task 7 review)
    store.update_lead(lead_id, status="sent_1", subject_1="s", body_1="b", batch_id=7)
    r = _client().put(f"/api/outreach/leads/{lead_id}/audit", json=_payload())
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_in_sequence"
    lead = store.get_lead(lead_id)
    assert lead["status"] == "sent_1" and lead["body_1"] == "b" and lead["batch_id"] == 7


def _route(path: str, method: str):
    for route in app_module.app.routes:
        if getattr(route, "path", None) == path and method in getattr(route, "methods", set()):
            return route
    raise AssertionError(f"no route {method} {path}")


def test_audit_routes_are_rate_limited(env, monkeypatch):
    wiring = {
        ("PUT", "/api/outreach/leads/{lead_id}/audit"): app_module.OUTREACH_AUDIT_PUT_RATE_LIMIT,
        ("GET", "/api/outreach/leads/{lead_id}/audit"): app_module.OUTREACH_AUDIT_GET_RATE_LIMIT,
        ("POST", "/api/outreach/leads/{lead_id}/audit/screenshots"): app_module.OUTREACH_SHOT_POST_RATE_LIMIT,
        ("GET", "/api/outreach/leads/{lead_id}/audit/screenshots/{name}"): app_module.OUTREACH_SHOT_GET_RATE_LIMIT,
    }
    for (method, path), limiter in wiring.items():
        calls = [d.call for d in _route(path, method).dependant.dependencies]
        assert limiter in calls and app_module.require_api_key in calls, (method, path)
    # and it bites: 30 PUTs a minute per key (a fresh key gets a fresh bucket)
    monkeypatch.setattr(app_module.config, "API_KEY", "rate-limit-test-key")
    c = TestClient(app_module.app, raise_server_exceptions=False, headers={"X-API-Key": "rate-limit-test-key"})
    codes = [c.put("/api/outreach/leads/99999/audit", json={}).status_code for _ in range(31)]
    assert codes[:30] == [404] * 30 and codes[30] == 429


def test_request_bodies_over_the_limit_get_413_before_reading(env):
    c = _client()
    lead_id = _lead()
    big = b"x" * (app_module.BODY_LIMIT_DEFAULT + 1)
    r = c.put(f"/api/outreach/leads/{lead_id}/audit", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["detail"]["code"] == "body_too_large"
    # the screenshot upload may be bigger, up to its own limit
    assert app_module.body_limit_for(f"/api/outreach/leads/{lead_id}/audit/screenshots") == 8 * 1024 * 1024
    assert app_module.body_limit_for("/api/import/upload") == 16 * 1024 * 1024
    r = c.post(f"/api/outreach/leads/{lead_id}/audit/screenshots", content=b"x" * (2 * 1024 * 1024),
               headers={"Content-Type": "application/json"})
    assert r.status_code == 422  # through the limit, refused as bad JSON
    r = c.post(f"/api/outreach/leads/{lead_id}/audit/screenshots", content=b"x" * (8 * 1024 * 1024 + 1),
               headers={"Content-Type": "application/json"})
    assert r.status_code == 413

    # no Content-Length (chunked): counted as it streams
    def chunks(total, size=256 * 1024):
        sent = 0
        while sent < total:
            n = min(size, total - sent)
            sent += n
            yield b" " * n

    r = c.put(f"/api/outreach/leads/{lead_id}/audit", content=chunks(app_module.BODY_LIMIT_DEFAULT + 10),
              headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    import json as _json
    small = _json.dumps(_payload()).encode()
    r = c.put(f"/api/outreach/leads/{lead_id}/audit", content=iter([small[:50], small[50:]]),
              headers={"Content-Type": "application/json"})
    assert r.status_code == 200, r.text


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
    folder = os.path.realpath(os.path.join(str(env), str(lead_id)))
    assert shot["file"].endswith(".png") and len(shot["file"]) == 16 + 4
    path = audits.screenshot_path(lead_id, shot["file"])
    assert os.path.dirname(os.path.realpath(path)) == folder
    assert not os.path.exists(os.path.join(str(env), "evil.png"))
    # stored outside the public screenshots folder
    assert os.path.commonpath([os.path.realpath(path), os.path.realpath(app_module.SCREENSHOTS_DIR)]) != \
        os.path.realpath(app_module.SCREENSHOTS_DIR)

    # a .png name with JPEG bytes is stored by its real type
    jpg = audits.save_screenshot(lead_id, "photo.png", JPEG, caption="", finding=None)
    assert jpg["file"].endswith(".jpg")

    gif = _image("GIF")
    for bad in (gif, b"<svg></svg>", b"", b"\x89PNG",
                b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,           # PNG magic, not an image
                b"\xff\xd8\xff\xe0" + b"<html>polyglot</html>",  # JPEG magic, not an image
                PNG[: len(PNG) // 2]):                           # truncated
        with pytest.raises(ValueError):
            audits.save_screenshot(lead_id, "x.png", bad, caption="", finding=None)
    with pytest.raises(ValueError):
        audits.save_screenshot(lead_id, "big.png", PNG + b"\x00" * (5 * 1024 * 1024 + 1 - len(PNG)),
                               caption="", finding=None)
    with pytest.raises(ValueError, match="40 megapixels"):
        audits.save_screenshot(lead_id, "huge.png", _image("PNG", size=(8000, 5001), mode="1"), caption="", finding=None)
    third = audits.save_screenshot(lead_id, "c.png", _image("PNG", (1, 2, 3)), caption="", finding=None)
    with pytest.raises(ValueError):  # finding 4 does not exist (3 findings)
        audits.save_screenshot(lead_id, "a.png", _image("PNG", (4, 5, 6)), caption="", finding=4)

    files = [s["file"] for s in audits.get_audits(lead_id)["manual"]["screenshots"]]
    assert files == [shot["file"], jpg["file"], third["file"]]
    assert sorted(os.listdir(folder)) == sorted(files)

    # the route: base64 JSON, the same rules
    url = f"/api/outreach/leads/{lead_id}/audit/screenshots"
    c = _client()
    r = c.post(url, json={"filename": "a.jpeg", "caption": "Grid", "finding": 2,
                          "content_base64": "data:image/png;base64,"
                          + base64.b64encode(_image("PNG", (7, 8, 9))).decode()})
    assert r.status_code == 200, r.text
    assert r.json()["screenshot"]["file"].endswith(".png")
    r = c.post(url, json={"filename": "a.gif", "content_base64": base64.b64encode(gif).decode()})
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


def test_public_screenshots_mount_never_serves_an_outreach_folder(tmp_path):
    from starlette.applications import Starlette
    from starlette.routing import Mount
    public_dir = tmp_path / "screenshots"
    (public_dir / "outreach" / "1").mkdir(parents=True)
    (public_dir / "outreach" / "1" / "abc.png").write_bytes(PNG)
    (public_dir / "public.jpg").write_bytes(JPEG)
    client = TestClient(Starlette(routes=[
        Mount("/screenshots", app=app_module._PublicScreenshots(directory=str(public_dir)))]))
    assert client.get("/screenshots/public.jpg").status_code == 200
    for path in ("/screenshots/outreach/1/abc.png", "/screenshots/OUTREACH/1/abc.png",
                 "/screenshots/outreach./1/abc.png", "/screenshots/outreach%20/1/abc.png",
                 "/screenshots/outreach.../1/abc.png", "/screenshots/Outreach . ./1/abc.png",
                 "/screenshots/outreach::$INDEX_ALLOCATION/1/abc.png",
                 "/screenshots/outreach/../outreach/1/abc.png", "/screenshots/./outreach/1/abc.png",
                 "/screenshots/outreach/1", "/screenshots/outreach"):
        assert client.get(path).status_code == 404, path
    for path in ("outreach.", "outreach ", "OUTREACH...", "outreach::$INDEX_ALLOCATION/1/abc.png",
                 "outreach\\1\\abc.png", "x/../outreach/1/abc.png"):
        assert app_module._is_outreach_shot_path(str(public_dir), path), path
    assert not app_module._is_outreach_shot_path(str(public_dir), "public.jpg")
    assert not app_module._is_outreach_shot_path(str(public_dir), "outreachy.png")


def test_legacy_screenshots_are_moved_out_of_the_public_folder(env):
    lead_id = _lead()
    _save_audit(lead_id)
    shot = audits.save_screenshot(lead_id, "a.png", PNG, caption="", finding=None)
    # pretend the first version wrote it under screenshots/outreach/<id>/
    legacy = os.path.join(audits.LEGACY_SHOTS_DIR, str(lead_id))
    os.makedirs(legacy)
    src = audits.screenshot_path(lead_id, shot["file"])
    os.replace(src, os.path.join(legacy, shot["file"]))
    with open(os.path.join(legacy, "notes.txt"), "w") as fh:
        fh.write("not a screenshot")
    assert audits.screenshot_path(lead_id, shot["file"]) is None

    assert audits.migrate_legacy_screenshots() == 1
    assert audits.screenshot_path(lead_id, shot["file"]) is not None
    assert not os.path.exists(os.path.join(legacy, shot["file"]))
    assert os.path.exists(os.path.join(legacy, "notes.txt"))  # unknown files are left alone
    assert audits.migrate_legacy_screenshots() == 0  # rerun is a no op
    r = _client().get(f"/api/outreach/leads/{lead_id}/audit/screenshots/{shot['file']}")
    assert r.status_code == 200 and r.content == PNG


def _legacy_copy(lead_id: int, content: bytes) -> tuple[str, str]:
    """Write a screenshot as the first version would have; (legacy path, name)."""
    import hashlib
    name = f"{hashlib.sha256(content).hexdigest()[:16]}.png"
    legacy = os.path.join(audits.LEGACY_SHOTS_DIR, str(lead_id))
    os.makedirs(legacy, exist_ok=True)
    path = os.path.join(legacy, name)
    with open(path, "wb") as fh:
        fh.write(content)
    return path, name


def test_legacy_clash_with_a_good_destination_drops_the_source(env):
    src, name = _legacy_copy(7, PNG)
    dest_dir = os.path.join(audits.SHOTS_DIR, "7")
    os.makedirs(dest_dir)
    with open(os.path.join(dest_dir, name), "wb") as fh:
        fh.write(PNG)
    assert audits.migrate_legacy_screenshots() == 0
    assert not os.path.exists(src)
    with open(os.path.join(dest_dir, name), "rb") as fh:
        assert fh.read() == PNG


def test_legacy_clash_with_a_bad_destination_replaces_it(env):
    src, name = _legacy_copy(7, PNG)
    dest_dir = os.path.join(audits.SHOTS_DIR, "7")
    os.makedirs(dest_dir)
    with open(os.path.join(dest_dir, name), "wb") as fh:
        fh.write(PNG[:20])  # truncated: its hash no longer matches its name
    assert audits.migrate_legacy_screenshots() == 1
    assert not os.path.exists(src)
    with open(os.path.join(dest_dir, name), "rb") as fh:
        assert fh.read() == PNG


def test_legacy_migration_continues_past_a_file_that_fails(env, monkeypatch):
    bad_src, bad_name = _legacy_copy(7, PNG)
    _, good_name = _legacy_copy(7, _image("PNG", (1, 2, 3)))
    real_move = audits.shutil.move

    def move(src, dest):
        if os.path.basename(src) == bad_name:
            raise OSError("disk says no")
        return real_move(src, dest)

    monkeypatch.setattr(audits.shutil, "move", move)
    assert audits.migrate_legacy_screenshots() == 1
    assert os.path.exists(bad_src)  # left in place for the next run
    assert os.path.exists(os.path.join(audits.SHOTS_DIR, "7", good_name))
    monkeypatch.setattr(audits.shutil, "move", real_move)
    assert audits.migrate_legacy_screenshots() == 1
    assert os.path.exists(os.path.join(audits.SHOTS_DIR, "7", bad_name))


def test_backup_copies_outreach_shots_and_skips_folders_in_screenshots(tmp_path):
    spec = importlib.util.spec_from_file_location("backup_data", os.path.join(ROOT, "scripts", "backup_data.py"))
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    shots = tmp_path / "screenshots"
    (shots / "outreach" / "1").mkdir(parents=True)
    (shots / "a.jpg").write_bytes(JPEG)
    mirror = tmp_path / "mirror"
    assert backup.mirror_screenshots(str(shots), str(mirror)) == 1
    assert sorted(os.listdir(mirror)) == ["a.jpg"]

    private = tmp_path / "outreach_shots"
    (private / "7").mkdir(parents=True)
    (private / "7" / "0123456789abcdef.png").write_bytes(PNG)
    dest = tmp_path / "backup" / "outreach_shots"
    assert backup.copy_outreach_shots(str(private), str(dest)) is True
    assert (dest / "7" / "0123456789abcdef.png").read_bytes() == PNG
    assert backup.copy_outreach_shots(str(private), str(dest)) is True  # again, over the old copy
    assert backup.copy_outreach_shots(str(tmp_path / "missing"), str(dest)) is False
    assert backup.OUTREACH_SHOTS.endswith(os.path.join("data", "outreach_shots"))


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


# ---------------------------------------------------------------- screenshot delete (2026-11-23)

def test_screenshot_delete_removes_entry_and_file_and_unqueues(env):
    lead_id = _lead()
    _save_audit(lead_id)
    keep = audits.save_screenshot(lead_id, "a.png", PNG, caption="", finding=1)
    gone = audits.save_screenshot(lead_id, "b.jpg", JPEG, caption="", finding=2)
    folder = os.path.realpath(os.path.join(str(env), str(lead_id)))
    store.update_lead(lead_id, status="queued", subject_1="s", body_1="b", variant_1="outreach-d1-india",
                      pdf_path="x.pdf", pdf_sha256="ab" * 32, queued_at="2026-11-17 10:00:00")
    c = _client()
    url = f"/api/outreach/leads/{lead_id}/audit/screenshots/{gone['file']}"
    r = c.delete(url)
    assert r.status_code == 200, r.text
    assert r.json() == {"deleted": gone["file"], "unqueued": True}
    files = [s["file"] for s in audits.get_audits(lead_id)["manual"]["screenshots"]]
    assert files == [keep["file"]]
    assert sorted(os.listdir(folder)) == [keep["file"]]
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready" and lead["pdf_sha256"] is None and lead["body_1"] is None
    # twice, an unknown name, a traversal name or another lead's file: 404, nothing removed
    assert c.delete(url).status_code == 404
    other = _lead(instagram_handle="other")
    _save_audit(other)
    for path in (f"/api/outreach/leads/{lead_id}/audit/screenshots/0123456789abcdef.png",
                 f"/api/outreach/leads/{lead_id}/audit/screenshots/..%2F..%2Fdatabase.sqlite",
                 f"/api/outreach/leads/{other}/audit/screenshots/{keep['file']}",
                 f"/api/outreach/leads/99999/audit/screenshots/{keep['file']}"):
        assert c.delete(path).status_code in (404, 405), path  # the encoded traversal never routes
    assert sorted(os.listdir(folder)) == [keep["file"]]


def test_screenshot_delete_refused_mid_sequence_and_needs_the_key(env, monkeypatch):
    lead_id = _lead()
    _save_audit(lead_id)
    shot = audits.save_screenshot(lead_id, "a.png", PNG, caption="", finding=1)
    url = f"/api/outreach/leads/{lead_id}/audit/screenshots/{shot['file']}"
    store.update_lead(lead_id, status="sent_1")
    r = _client().delete(url)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_in_sequence"
    assert audits.screenshot_path(lead_id, shot["file"])
    monkeypatch.setattr(app_module.config, "API_KEY", "secret")
    store.update_lead(lead_id, status="ready")
    assert TestClient(app_module.app, raise_server_exceptions=False).delete(url).status_code == 401
    # draft state only: not on the prep key's route table, and wired to its own limiter
    assert not app_module._prep_key_allows("DELETE", f"/api/outreach/leads/{lead_id}/audit/screenshots/{shot['file']}")
    calls = [d.call for d in _route("/api/outreach/leads/{lead_id}/audit/screenshots/{name}", "DELETE")
             .dependant.dependencies]
    assert app_module.OUTREACH_SHOT_DELETE_RATE_LIMIT in calls and app_module.require_api_key in calls


def test_lead_list_says_which_leads_have_a_manual_audit(env):
    done, todo = _lead(), _lead(instagram_handle="todo", email="b@todo.in")
    _save_audit(done)
    rows = {r["id"]: r for r in _client().get("/api/outreach/leads").json()["leads"]}
    assert rows[done]["has_manual_audit"] is True and rows[todo]["has_manual_audit"] is False
