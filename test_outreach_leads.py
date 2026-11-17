"""Outreach lead store, lead rules (industry, geography, score 1 to 5) and
archive, never delete (schema v19, Task 4)."""
import sqlite3

import pytest

from import_test_support import make_row, use_temp_db
from outreach import leads, store
from storage import db, import_store


def _full_lead(**over) -> dict:
    lead = {
        "company": "Glow Co", "email": "Founder@GlowCo.in", "instagram_handle": "@GlowCo",
        "industry": "d2c_ecommerce", "geography": "india", "sells_d2c": True, "brand_visible": True,
        "auto_snapshot": {"profile": {"analyzed": True, "activity_known": True,
                                      "followers": 12000, "posts_last_30_days": 9}},
    }
    lead.update(over)
    return lead


def _ready(**over):
    row = make_row(**over)
    row.update(status="ready", skip_reason=None)
    return row


# ---------------------------------------------------------------- migration

def test_v19_migration_adds_tables_and_import_archive_columns_and_is_rerunnable(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    db.init_db()  # second run is a no op
    conn = sqlite3.connect(db.DB_PATH)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        import_cols = {r[1] for r in conn.execute("PRAGMA table_info(import_leads)")}
        lead_cols = {r[1] for r in conn.execute("PRAGMA table_info(outreach_leads)")}
        batch_cols = {r[1] for r in conn.execute("PRAGMA table_info(outreach_batches)")}
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 19

        # An interrupted v19 (columns already there, version still 18) finishes on rerun.
        conn.execute("PRAGMA user_version = 18")
        conn.commit()
    finally:
        conn.close()
    db.init_db()

    assert {"outreach_leads", "outreach_batches"} <= tables
    assert {"archived_reason", "archived_at"} <= import_cols
    assert {
        "company", "contact_name", "contact_role", "email", "website", "instagram_handle",
        "industry", "geography", "revenue_band", "sells_d2c", "brand_visible",
        "source", "source_ref", "auto_snapshot_json", "score", "score_json",
        "status", "archived_reason", "archived_at", "last_error",
        "subject_1", "body_1", "variant_1", "pdf_path", "pdf_sha256", "queued_at",
        "batch_id", "touch1_sent_at", "touch1_message_id", "touch1_history_id",
        "touch2_due_at", "touch2_sent_at", "touch2_history_id", "replied_at", "inactive_reason",
        "created_at", "updated_at",
    } <= lead_cols
    assert {"id", "created_at", "geography", "lead_ids_json", "status",
            "sent_count", "failed_count", "error"} <= batch_cols
    assert {"idx_outreach_leads_status", "idx_outreach_leads_email",
            "idx_outreach_leads_handle"} <= indexes
    conn = sqlite3.connect(db.DB_PATH)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 19
    finally:
        conn.close()


def test_v18_database_with_import_rows_upgrades_and_keeps_them(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    batch = import_store.create_batch("a.csv", [_ready(email="a@x.com")])
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("DROP TABLE outreach_leads")
    conn.execute("DROP TABLE outreach_batches")
    conn.execute("PRAGMA user_version = 18")
    conn.commit()
    conn.close()
    db.init_db()
    page = import_store.list_leads(batch)
    assert page["total"] == 1 and page["leads"][0]["archived_reason"] is None
    assert store.list_leads() == []


# ---------------------------------------------------------------- status

def test_lead_without_handle_is_needs_research(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    assert leads.base_status({"instagram_handle": ""}) == "needs_research"
    assert leads.base_status({"instagram_handle": None}) == "needs_research"
    assert leads.base_status({}) == "needs_research"
    assert leads.base_status({"instagram_handle": "not a handle!"}) == "needs_research"
    lead_id = store.create_lead({"company": "No Handle Co", "email": "a@b.com", "source": "import"})
    assert store.get_lead(lead_id)["status"] == "needs_research"


def test_lead_with_handle_is_ready(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    assert leads.base_status({"instagram_handle": "glowco"}) == "ready"
    lead_id = store.create_lead(_full_lead())
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready"
    assert lead["instagram_handle"] == "glowco"
    assert lead["email"] == "founder@glowco.in"
    assert lead["sells_d2c"] is True and lead["brand_visible"] is True
    assert lead["auto_snapshot_json"]["profile"]["followers"] == 12000
    assert lead["revenue_band"] == "unknown"


def test_normalise_handle_follows_the_frontend_rules():
    assert leads.normalise_handle("@GlowCo") == "glowco"
    assert leads.normalise_handle("https://www.instagram.com/glow.co_/?hl=en") == "glow.co_"
    assert leads.normalise_handle("instagram.com/glowco/") == "glowco"
    assert leads.normalise_handle("  glowco  ") == "glowco"
    assert leads.normalise_handle("") == ""
    assert leads.normalise_handle(None) == ""
    assert leads.normalise_handle("glow co") == ""
    assert leads.normalise_handle("a" * 31) == ""
    assert leads.normalise_handle("https://instagram.com/p/Cxyz123/") == ""


# Review fix round 1: input -> expected handle ("" = not a profile username).
HANDLE_CASES = [
    ("glowco", "glowco"),
    ("@GlowCo", "glowco"),
    ("glow.co_", "glow.co_"),
    ("glowco/", "glowco"),
    ("glowco\n", "glowco"),
    ("  @glowco \t", "glowco"),
    ("https://www.instagram.com/glow.co_/?hl=en", "glow.co_"),
    ("http://m.instagram.com/glowco", "glowco"),
    ("instagram.com/glowco/", "glowco"),
    ("instagram.com/_u/foo", "foo"),
    ("https://instagram.com/_u/foo/", "foo"),
    # Round 2: a bare dotted token is a username (Indian brands use these).
    ("glowco.com", "glowco.com"),
    ("glow.co", "glow.co"),
    ("brand.in", "brand.in"),
    ("@Shop.Com.Au", "shop.com.au"),
    ("instagram.com/glowco.com", "glowco.com"),
    ("https://glowco.com", ""),
    ("glowco.com/about", ""),
    ("glowco.com/", ""),
    (".glowco", ""),
    ("www.instagram.com", ""),
    ("www.instagram.com/glowco", "glowco"),
    ("www.glowco.in", ""),
    ("facebook.com/glowco", ""),
    ("https://facebook.com/glowco", ""),
    ("ig.me/foo", ""),
    ("instagr.am/foo", ""),
    ("instagram.com", ""),
    ("https://instagram.com/", ""),
    ("instagram.com/_u/", ""),
    ("instagram.com/about", ""),
    ("instagram.com/developer", ""),
    ("instagram.com/legal/terms", ""),
    ("instagram.com/accounts/login", ""),
    ("instagram.com/explore/tags/x", ""),
    ("instagram.com/reel/abc", ""),
    ("https://glowco", ""),
    ("foo.", ""),
    ("@foo.", ""),
    ("foo..bar", ""),
    ("foo\n/bar", ""),
    ("foo bar", ""),
    ("", ""),
    # Task 4 re-review: more non profile paths, ambiguous slash tokens, whitespace.
    ("instagram.com/share/reel/abc", ""),
    ("https://www.instagram.com/s/abc", ""),
    ("instagram.com/login", ""),
    ("instagram.com/web/x", ""),
    ("instagram.com/challenge", ""),
    ("instagram.com/emails/settings", ""),
    ("instagram.com/oauth/authorize", ""),
    ("instagram.com/nametag", ""),
    ("instagram.com/directory/profiles", ""),
    ("instagram.com/privacy", ""),
    ("instagram.com/press", ""),
    ("instagram.com/download", ""),
    ("instagram.com/topics/x", ""),
    ("instagram.com/popular/x", ""),
    ("instagram.com/locations/123", ""),
    ("instagram.com/tags/x", ""),
    ("instagram.com/invites/contact", ""),
    ("instagram.com/explore", ""),
    ("instagram.com/_u/_u/foo", ""),
    ("foo/bar", ""),
    ("mybrand/p/xyz", ""),
    ("@mybrand/reels", ""),
    (" glowco﻿", "glowco"),
    ("﻿ @glowco \t", "glowco"),
    (" \x0b\x0cglowco\r\n", "glowco"),
    ("glowco\x00", ""),
    ("\x1fglowco", ""),
    ("glowco\x85", ""),
    ("glow\u0007co", ""),
    (" glowco", ""),
    ("glowco ", ""),
]


@pytest.mark.parametrize("raw,expected", HANDLE_CASES)
def test_normalise_handle_review_cases(raw, expected):
    assert leads.normalise_handle(raw) == expected


def test_frontend_parser_follows_the_same_rules():
    import json
    import pathlib
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    module = (pathlib.Path(__file__).parent / "frontend" / "src" / "fullAudit.js").resolve().as_uri()
    script = (
        f"import {{ parseInstagramUsername }} from {json.dumps(module)};\n"
        "let data = '';\n"
        "process.stdin.on('data', c => data += c);\n"
        "process.stdin.on('end', () => {\n"
        "  const out = JSON.parse(data).map(s => parseInstagramUsername(s));\n"
        "  process.stdout.write(JSON.stringify(out));\n"
        "});\n"
    )
    raws = [raw for raw, _ in HANDLE_CASES]
    done = subprocess.run(
        [node, "--input-type=module", "-e", script], input=json.dumps(raws),
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    got = [(v or "").lower() for v in json.loads(done.stdout)]
    assert got == [expected for _, expected in HANDLE_CASES]


# ---------------------------------------------------------------- score

def _numbers(followers=12000, posts=9):
    return {"followers": followers, "posts_last_30_days": posts}


def test_score_counts_the_five_criteria():
    lead = _full_lead()
    result = leads.score(lead, _numbers())
    assert result["score"] == 5
    assert result["criteria"] == {
        "has_instagram": True, "followers_in_range": True, "posts_regularly": True,
        "sells_d2c": True, "brand_visible": True,
    }
    assert len(result["reasons"]) >= 5

    assert leads.score(_full_lead(instagram_handle=""), _numbers())["score"] == 0
    assert leads.score(_full_lead(instagram_handle=None), _numbers())["criteria"]["has_instagram"] is False

    def in_range(f):
        return leads.score(lead, _numbers(followers=f))["criteria"]["followers_in_range"]

    assert in_range(4_999) is False
    assert in_range(5_000) is True
    assert in_range(500_000) is True
    assert in_range(500_001) is False
    assert leads.score(lead, _numbers(followers=4_999))["score"] == 4

    no_checks = leads.score(_full_lead(sells_d2c=False, brand_visible=0), _numbers())
    assert no_checks["score"] == 3
    assert no_checks["criteria"]["sells_d2c"] is False and no_checks["criteria"]["brand_visible"] is False

    assert leads.score(lead, _numbers(posts=3))["criteria"]["posts_regularly"] is False
    assert leads.score(lead, _numbers(posts=4))["criteria"]["posts_regularly"] is True


@pytest.mark.parametrize("value,expected", [
    (True, True), (1, True), ("true", True), ("1", True), ("yes", True), (" Yes ", True),
    (False, False), (0, False), (None, False), ("false", False), ("0", False), ("no", False),
    ("", False), (2, False), ("maybe", False), ([1], False),
])
def test_operator_checkboxes_are_read_strictly(value, expected):
    result = leads.score(_full_lead(sells_d2c=value, brand_visible=value), _numbers())
    assert result["criteria"]["sells_d2c"] is expected
    assert result["criteria"]["brand_visible"] is expected


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "nan", "inf", "-inf", "1e999"])
def test_non_finite_numbers_are_unknown(value):
    numbers = leads.effective_numbers(_full_lead(), {"source": "manual", "numbers": {"followers": value}})
    assert numbers["followers"] == 12000  # falls back to the snapshot
    assert numbers["sources"]["followers"] == "auto"


def test_handle_without_a_readable_profile_does_not_count_as_has_instagram():
    result = leads.score(_full_lead(), {"followers": None, "posts_last_30_days": None})
    assert result["criteria"]["has_instagram"] is False
    assert result["score"] == 2  # only the two operator checkboxes


def test_unknown_posting_activity_never_counts():
    lead = _full_lead()
    assert leads.score(lead, _numbers(posts=None))["criteria"]["posts_regularly"] is False
    assert leads.score(lead, {"followers": 12000})["criteria"]["posts_regularly"] is False

    # An auto snapshot that could not read the posting activity reports it unknown, not zero
    # and not the reader's default.
    unread = _full_lead(auto_snapshot={"profile": {
        "analyzed": True, "activity_known": False, "followers": 12000, "posts_last_30_days": 9}})
    numbers = leads.effective_numbers(unread, None)
    assert numbers["posts_last_30_days"] is None
    assert numbers["followers"] == 12000
    assert leads.score(unread, numbers)["criteria"]["posts_regularly"] is False

    unreadable = _full_lead(auto_snapshot={"profile": {"analyzed": False, "followers": 0}})
    assert leads.effective_numbers(unreadable, None)["followers"] is None


def test_manual_numbers_win_over_auto_snapshot():
    lead = _full_lead()
    auto = leads.effective_numbers(lead, None)
    assert auto["followers"] == 12000 and auto["posts_last_30_days"] == 9
    assert auto["sources"]["followers"] == "auto"

    manual = {"source": "manual", "numbers": {"followers": 4800, "posts_last_30_days": 2}}
    numbers = leads.effective_numbers(lead, manual)
    assert numbers["followers"] == 4800
    assert numbers["posts_last_30_days"] == 2
    assert numbers["sources"]["followers"] == "manual"
    assert leads.score(lead, numbers)["score"] == 3

    # A number the auditor left blank falls back to the snapshot.
    partial = {"source": "manual", "numbers": {"followers": "15,200", "posts_last_30_days": None}}
    numbers = leads.effective_numbers(lead, partial)
    assert numbers["followers"] == 15200
    assert numbers["posts_last_30_days"] == 9
    assert numbers["sources"]["posts_last_30_days"] == "auto"

    # A raw table row (numbers_json still encoded) reads the same.
    raw = {"source": "manual", "numbers_json": '{"followers": 4800}'}
    assert leads.effective_numbers(lead, raw)["followers"] == 4800

    # Nothing anywhere: every number unknown.
    bare = leads.effective_numbers({"instagram_handle": "x"}, None)
    assert bare["followers"] is None and bare["posts_last_30_days"] is None


# ---------------------------------------------------------------- geography / industry

def test_geography_from_country():
    got = [leads.geography_from_country(c) for c in
           ("India", "United Arab Emirates", "UAE", "United Kingdom", "Singapore", "Germany")]
    assert got == ["india", "uae", "uae", "uk_sg", "uk_sg", "other"]
    assert leads.geography_from_country("  india ") == "india"
    assert leads.geography_from_country("") == "other"
    assert leads.geography_from_country(None) == "other"
    assert set(leads.GEOGRAPHIES) == {"india", "uae", "uk_sg", "other"}


def test_industries_are_the_approved_list():
    assert set(leads.INDUSTRIES) == {
        "d2c_ecommerce", "healthcare_aesthetics", "real_estate", "restaurants_fnb", "edtech_coaching",
    }
    assert set(leads.REVENUE_BANDS) == {"under_5cr", "5_50cr", "over_50cr", "unknown"}
    assert set(leads.ARCHIVE_REASONS) == {
        "b2b_manufacturer", "agriculture", "textile_exporter", "it_services",
        "no_consumer_instagram", "other_off_target",
    }
    assert leads.STATUSES == (
        "needs_research", "ready", "queued", "sending_1", "sent_1", "sending_2", "inactive",
        "replied_manual", "bounced", "unsubscribed", "failed", "check_delivery",
    )


def test_off_target_reason():
    assert leads.off_target_reason("Agriculture", "") == "agriculture"
    assert leads.off_target_reason("Textiles exporter", "") == "textile_exporter"
    assert leads.off_target_reason("Information Technology & Services", "") == "it_services"
    assert leads.off_target_reason("Industrial machinery manufacturer", "") == "b2b_manufacturer"
    assert leads.off_target_reason("Cosmetics", "") is None
    assert leads.off_target_reason("Restaurants", "") is None
    assert leads.off_target_reason("Apparel & Fashion", "Glow Clothing") is None
    assert leads.off_target_reason("", "") is None
    assert leads.off_target_reason(None, None) is None
    # The organisation is checked when the industry says nothing.
    assert leads.off_target_reason("", "Shree Krishi Seeds") == "agriculture"
    assert leads.off_target_reason("", "Acme Infotech Pvt Ltd") == "it_services"


@pytest.mark.parametrize("industry,org,expected", [
    # still caught
    ("Agriculture", "", "agriculture"),
    ("Textiles exporter", "", "textile_exporter"),
    ("Information Technology & Services", "", "it_services"),
    ("Industrial machinery manufacturer", "", "b2b_manufacturer"),
    # false positives the review listed: a consumer or D2C word wins
    ("Textiles", "Glow Fashion Label", None),
    ("Textiles", "Ruh Apparel", None),
    ("", "Kurta Wear Co", None),
    ("Farming", "Green Farm to Table Cafe", None),
    ("Farming", "Hill Organic Bakery", None),
    ("", "Sunrise Agro Resort", None),
    ("Agriculture", "Valley Tourism", None),
    ("", "Pixel Seeds Studio", None),
    ("", "Smile Dental Clinic", None),
    ("", "Indie D2C Brand", None),
    ("Cosmetics", "Herbal Industries", None),
    ("Restaurants", "", None),
    # false negatives the review listed: caught from the organisation name
    ("", "Bharat Agro Pvt Ltd", "agriculture"),
    ("", "Kisan Traders", "agriculture"),
    ("", "Shree Seeds", "agriculture"),
    ("", "National Fertilizer Co", "agriculture"),
    ("", "Rangoli Garments Exporter", "textile_exporter"),
    ("", "Global Exporters", "b2b_manufacturer"),
    ("", "Acme Software Pvt Ltd", "it_services"),
    ("", "Nimbus Techsoft", "it_services"),
    ("", "Kappa Infosoft", "it_services"),
    ("", "Babysoft Diapers", None),
    ("", "", None),
])
def test_off_target_review_cases(industry, org, expected):
    assert leads.off_target_reason(industry, org) == expected


def test_off_target_suggestion_names_the_matched_keyword():
    hit = leads.off_target_suggestion("Information Technology & Services", "Acme")
    assert hit == {"reason": "it_services", "matched": "Information Technology", "field": "industry"}
    hit = leads.off_target_suggestion("", "Nimbus Techsoft")
    assert hit["reason"] == "it_services" and hit["field"] == "organization"
    assert hit["matched"].lower() == "techsoft"
    assert leads.off_target_suggestion("Cosmetics", "") is None


# ---------------------------------------------------------------- store

def test_archive_hides_from_default_list_and_keeps_data(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    keep = store.create_lead(_full_lead())
    gone = store.create_lead(_full_lead(company="Agro Co", email="x@agro.in", instagram_handle="agroco"))

    store.archive(gone, "agriculture")
    assert [l["id"] for l in store.list_leads()] == [keep]
    archived = store.get_lead(gone)
    assert archived is not None
    assert archived["company"] == "Agro Co"
    assert archived["archived_reason"] == "agriculture" and archived["archived_at"]
    assert {l["id"] for l in store.list_leads(include_archived=True)} == {keep, gone}
    assert store.find_active_by_email("X@agro.in") == []

    with pytest.raises(ValueError):
        store.archive(keep, "not_a_reason")

    store.unarchive(gone)
    restored = store.get_lead(gone)
    assert restored["archived_reason"] is None and restored["archived_at"] is None
    assert {l["id"] for l in store.list_leads()} == {keep, gone}
    assert [l["id"] for l in store.find_active_by_email("x@AGRO.in")] == [gone]

    conn = sqlite3.connect(db.DB_PATH)
    assert conn.execute("SELECT COUNT(*) FROM outreach_leads").fetchone()[0] == 2
    conn.close()


@pytest.mark.parametrize("value,expected", [
    ("false", False), ("no", False), ("0", False), ("", False), (2, False), ("maybe", False),
    (None, False), (False, False), (True, True), (1, True), ("true", True), ("yes", True), ("1", True),
])
def test_store_reads_operator_checkboxes_strictly(monkeypatch, tmp_path, value, expected):
    use_temp_db(monkeypatch, tmp_path)
    lead_id = store.create_lead(_full_lead(sells_d2c=value, brand_visible=value))
    lead = store.get_lead(lead_id)
    assert lead["sells_d2c"] is expected and lead["brand_visible"] is expected
    store.update_lead(lead_id, sells_d2c=True, brand_visible=True)
    store.update_lead(lead_id, sells_d2c=value, brand_visible=value)
    lead = store.get_lead(lead_id)
    assert lead["sells_d2c"] is expected and lead["brand_visible"] is expected


def test_string_false_checkboxes_do_not_inflate_the_score(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    lead = store.get_lead(store.create_lead(_full_lead(sells_d2c="false", brand_visible="no")))
    assert lead["sells_d2c"] is False and lead["brand_visible"] is False
    assert leads.score(lead, _numbers())["score"] == 3


def test_list_leads_filters_by_status_and_geography(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    a = store.create_lead(_full_lead())
    b = store.create_lead(_full_lead(email="b@x.ae", instagram_handle="", geography="uae"))
    assert [l["id"] for l in store.list_leads(status="needs_research")] == [b]
    assert [l["id"] for l in store.list_leads(geography="india")] == [a]
    assert store.list_leads(status="ready", geography="uae") == []


def test_create_lead_rejects_unknown_values(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        store.create_lead(_full_lead(geography="mars"))
    with pytest.raises(ValueError):
        store.create_lead(_full_lead(status="whatever"))
    with pytest.raises(ValueError):
        store.create_lead(_full_lead(revenue_band="lots"))
    with pytest.raises(ValueError):
        store.create_lead(_full_lead(id=99))


def test_find_by_handle(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    lead_id = store.create_lead(_full_lead())
    assert store.find_by_handle("https://instagram.com/GLOWCO")["id"] == lead_id
    assert store.find_by_handle("someoneelse") is None
    assert store.find_by_handle("") is None


def test_update_lead_compare_and_set(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    lead_id = store.create_lead(_full_lead())
    before = store.get_lead(lead_id)

    assert store.update_lead(lead_id, only_if_status=("queued",), status="sending_1") is False
    assert store.get_lead(lead_id) == before

    assert store.update_lead(lead_id, only_if_status=("ready",), status="queued",
                             score=5, score_json={"score": 5}) is True
    after = store.get_lead(lead_id)
    assert after["status"] == "queued" and after["score"] == 5
    assert after["score_json"] == {"score": 5}
    assert after["updated_at"]

    with pytest.raises(ValueError):
        store.update_lead(lead_id, id=7)
    with pytest.raises(ValueError):
        store.update_lead(lead_id, status="nope")
    assert store.update_lead(999, status="ready") is False


def test_update_lead_only_if_status_edge_cases(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    lead_id = store.create_lead(_full_lead())
    before = store.get_lead(lead_id)

    # An empty status set matches nothing: no write at all.
    assert store.update_lead(lead_id, only_if_status=(), status="queued") is False
    assert store.update_lead(lead_id, only_if_status=[], status="queued") is False
    assert store.get_lead(lead_id) == before

    # A bare string is one status, not a set of characters.
    assert store.update_lead(lead_id, only_if_status="queued", status="sending_1") is False
    assert store.update_lead(lead_id, only_if_status="ready", status="queued") is True
    assert store.get_lead(lead_id)["status"] == "queued"
    assert store.update_lead(lead_id, only_if_status=["queued"], status="ready") is True


def test_ready_or_queued_needs_a_handle(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    for status in ("ready", "queued"):
        with pytest.raises(ValueError):
            store.create_lead(_full_lead(instagram_handle="", status=status))
        with pytest.raises(ValueError):
            store.create_lead(_full_lead(instagram_handle="https://glowco.com", status=status))

    no_handle = store.create_lead(_full_lead(email="n@x.in", instagram_handle=""))
    with pytest.raises(ValueError):
        store.update_lead(no_handle, status="ready")
    with pytest.raises(ValueError):
        store.update_lead(no_handle, status="queued", instagram_handle="")
    assert store.get_lead(no_handle)["status"] == "needs_research"
    # Setting a handle and ready together is fine.
    assert store.update_lead(no_handle, status="ready", instagram_handle="@newco") is True
    assert store.get_lead(no_handle)["status"] == "ready"

    # Clearing the handle drops a ready or queued lead back to needs_research ...
    ready = store.create_lead(_full_lead())
    assert store.update_lead(ready, instagram_handle="") is True
    lead = store.get_lead(ready)
    assert lead["status"] == "needs_research" and lead["instagram_handle"] is None
    queued = store.create_lead(_full_lead(email="q@x.in", instagram_handle="qco", status="queued"))
    store.update_lead(queued, instagram_handle="not a handle")
    assert store.get_lead(queued)["status"] == "needs_research"

    # ... but never rewrites a lead that is already in its sequence.
    sent = store.create_lead(_full_lead(email="s@x.in", instagram_handle="sco", status="sent_1"))
    store.update_lead(sent, instagram_handle="")
    assert store.get_lead(sent)["status"] == "sent_1"


# ---------------------------------------------------------------- import leads

def test_import_list_leads_excludes_archived_by_default(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    batch = import_store.create_batch("a.csv", [_ready(email="a@x.com"), _ready(email="b@x.com")])
    ids = [l["id"] for l in import_store.list_leads(batch)["leads"]]

    assert import_store.archive_lead(ids[1], "textile_exporter") is True
    page = import_store.list_leads(batch)
    assert [l["id"] for l in page["leads"]] == [ids[0]] and page["total"] == 1
    everything = import_store.list_leads(batch, include_archived=True)
    assert everything["total"] == 2
    archived = import_store.get_lead(ids[1])
    assert archived["archived_reason"] == "textile_exporter" and archived["archived_at"]
    assert import_store.next_leads_to_audit(batch, 10) == [ids[0]]
    assert import_store.lead_ids_in_batch(batch, [ids[1], ids[0]]) == [ids[0]]
    assert import_store.lead_ids_in_batch(batch, ids, statuses=("ready",)) == [ids[0]]

    with pytest.raises(ValueError):
        import_store.archive_lead(ids[0], "bad")

    assert import_store.unarchive_lead(ids[1]) is True
    assert import_store.list_leads(batch)["total"] == 2
    assert import_store.get_lead(ids[1])["archived_at"] is None
