"""Find leads (outreach/prospect.py): one button from niche + city to scored
outreach leads. Every network step is faked; nothing reads Instagram, Maps
or a website, and nothing is ever sent or queued."""
import pytest

from import_test_support import client_with_key, use_temp_db
from outreach import audits, prospect, service, store, suggest
from scrapers.social.base import SocialProfile
from scrapers.social.instagram_web import InstagramThrottle


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(audits, "SHOTS_DIR", str(tmp_path / "outreach_shots"))
    return tmp_path


def _profile(handle="glowco", followers=12000, posts30=9, bio="Clean skincare. Shop below", analyzed=True,
             link_url=""):
    return SocialProfile(platform="instagram", handle=handle, url=f"https://www.instagram.com/{handle}/",
                         display_name=handle, bio=bio, followers=followers, following=200, posts_count=300,
                         posts_last_30_days=posts30, analyzed=analyzed, activity_known=True,
                         link_url=link_url, has_link_in_bio=bool(link_url), last_post_age_days=2)


def _deps(rows, *, handles=None, profiles=None, email="hello@glowco.in", wait=None):
    calls = {"handles": [], "reads": [], "sleeps": []}
    handles = handles or {}
    profiles = profiles or {}
    waits = list(wait or [])

    async def search(niche, city, limit):
        return rows

    async def find_handles(website):
        calls["handles"].append(website)
        return {"instagram": handles.get(website, "")}

    def read(handle):
        calls["reads"].append(handle)
        value = profiles[handle]
        if isinstance(value, list):
            item = value.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return value

    async def sleep(s):
        calls["sleeps"].append(s)

    deps = prospect.Deps(
        search=search, find_handles=find_handles, read_instagram=read,
        ig_wait_seconds=lambda: waits.pop(0) if waits else 0,
        check_link=lambda url: None, find_email=lambda website: email, sleep=sleep,
    )
    deps.calls = calls
    return deps


def _job(**over):
    params, problems = prospect.clean_params({"niche": "skincare brand", "city": "Mumbai", **over})
    assert problems == []
    return prospect.Job(id="test", params=params)


def _row(company, website):
    return {"Company": company, "Website": website, "Category": ""}


async def test_a_qualifying_business_becomes_a_scored_outreach_lead(env):
    deps = _deps([_row("Glow Co", "https://glowco.in")],
                 handles={"https://glowco.in": "https://www.instagram.com/glowco/"},
                 profiles={"glowco": _profile()})
    job = _job()
    await prospect.run(job, deps)

    assert job.state == "done" and job.added == 1
    result = job.results[0]
    assert result["outcome"] == "added" and result["email"] == "hello@glowco.in"
    lead = store.get_lead(result["lead_id"])
    assert lead["source"] == "find_leads"
    assert lead["instagram_handle"] == "glowco"
    assert lead["industry"] == "d2c_ecommerce" and lead["geography"] == "india"
    assert lead["score"] == 4  # brand_visible is never assumed
    assert lead["status"] == "ready"  # never queued or sent by this job
    auto = audits.get_audits(lead["id"])["auto"]
    assert auto and auto["numbers"]["followers"] == 12000


async def test_off_target_and_incomplete_listings_are_skipped_before_any_instagram_read(env):
    rows = [{"Company": "Shree Agro Fertilizers", "Website": "https://agro.example", "Category": ""},
            _row("No Site Cafe", ""),
            _row("Plain Co", "https://plain.example")]
    deps = _deps(rows)
    job = _job()
    await prospect.run(job, deps)

    codes = [r["reason_code"] for r in job.results]
    assert codes == ["off_target", "no_website", "no_instagram"]
    assert deps.calls["handles"] == ["https://plain.example"]
    assert deps.calls["reads"] == []
    assert job.added == 0 and "fewer than" in job.stage


async def test_a_small_account_is_skipped_with_the_reason(env):
    deps = _deps([_row("Tiny Co", "https://tiny.example")],
                 handles={"https://tiny.example": "https://instagram.com/tinyco"},
                 profiles={"tinyco": _profile("tinyco", followers=800)})
    job = _job()
    await prospect.run(job, deps)
    r = job.results[0]
    assert r["outcome"] == "skipped" and r["reason_code"] == "low_score"
    assert "800 followers" in r["reason"]
    assert store.list_leads() == []


async def test_an_existing_outreach_lead_is_not_read_again(env):
    service.create_from_payload({"company": "Glow Co", "instagram_handle": "glowco", "source": "manual"})
    deps = _deps([_row("Glow Co", "https://glowco.in")],
                 handles={"https://glowco.in": "https://www.instagram.com/glowco/"},
                 profiles={"glowco": _profile()})
    job = _job()
    await prospect.run(job, deps)
    assert job.results[0]["reason_code"] == "duplicate"
    assert deps.calls["reads"] == []


async def test_it_waits_for_the_instagram_read_limit_instead_of_failing(env):
    deps = _deps([_row("Glow Co", "https://glowco.in")],
                 handles={"https://glowco.in": "https://www.instagram.com/glowco/"},
                 profiles={"glowco": _profile()}, wait=[12.0, 4.0, 0.0])
    job = _job()
    await prospect.run(job, deps)
    assert job.added == 1
    assert deps.calls["sleeps"] == [5.0, 4.0]


async def test_an_instagram_read_that_crashes_once_is_retried(env):
    deps = _deps([_row("Glow Co", "https://glowco.in")],
                 handles={"https://glowco.in": "https://www.instagram.com/glowco/"},
                 profiles={"glowco": [RuntimeError("browser hiccup"), _profile()]})
    job = _job()
    await prospect.run(job, deps)
    assert job.added == 1 and deps.calls["reads"] == ["glowco", "glowco"]


async def test_an_unreadable_profile_is_skipped_with_instagrams_note(env):
    deps = _deps([_row("Glow Co", "https://glowco.in")],
                 handles={"https://glowco.in": "https://www.instagram.com/glowco/"},
                 profiles={})
    deps.read_instagram = lambda h: SocialProfile(platform="instagram", handle=h, url="", analyzed=False,
                                                  note="This Instagram account is private.")
    job = _job()
    await prospect.run(job, deps)
    assert job.results[0]["reason_code"] == "instagram_unreadable"
    assert "private" in job.results[0]["reason"]


async def test_it_stops_once_the_target_is_reached(env):
    rows = [_row(f"Brand {i}", f"https://b{i}.example") for i in range(5)]
    deps = _deps(rows, handles={f"https://b{i}.example": f"https://instagram.com/brand{i}" for i in range(5)},
                 profiles={f"brand{i}": _profile(f"brand{i}", bio="Skincare") for i in range(5)},
                 email="")
    job = _job(target=2)
    await prospect.run(job, deps)
    assert job.added == 2 and len(deps.calls["reads"]) == 2
    assert "no published email" in job.results[0]["reason"]
    assert not store.get_lead(job.results[0]["lead_id"]).get("email")


async def test_a_bio_email_wins_over_a_site_lookup(env):
    deps = _deps([_row("Glow Co", "https://glowco.in")],
                 handles={"https://glowco.in": "https://www.instagram.com/glowco/"},
                 profiles={"glowco": _profile(bio="Clean skincare. Orders: Orders@GlowCo.in")},
                 email="info@other.example")
    job = _job()
    await prospect.run(job, deps)
    assert job.results[0]["email"] == "orders@glowco.in"


async def test_cancel_stops_before_the_next_business(env):
    rows = [_row(f"Brand {i}", f"https://b{i}.example") for i in range(3)]
    deps = _deps(rows, handles={f"https://b{i}.example": f"https://instagram.com/brand{i}" for i in range(3)},
                 profiles={f"brand{i}": _profile(f"brand{i}") for i in range(3)})
    job = _job()
    original = deps.read_instagram

    def read_then_cancel(handle):
        job.cancel = True
        return original(handle)

    deps.read_instagram = read_then_cancel
    await prospect.run(job, deps)
    assert job.state == "cancelled" and job.added == 1


async def test_a_crash_ends_the_job_with_a_clear_message(env):
    async def boom(*a):
        raise RuntimeError("Maps quota exceeded")

    deps = _deps([])
    deps.search = boom
    job = _job()
    await prospect.run(job, deps)
    assert job.state == "failed" and "Maps quota exceeded" in job.stage


def test_params_are_validated_and_defaulted():
    params, problems = prospect.clean_params({"niche": "", "city": ""})
    assert len(problems) == 2
    params, problems = prospect.clean_params({"niche": "dental clinic", "city": "Pune", "target": 500})
    assert problems == []
    assert params["industry"] == "healthcare_aesthetics"
    assert params["target"] == prospect.MAX_TARGET and params["geography"] == "india"
    _, problems = prospect.clean_params({"niche": "cafe", "city": "Pune", "geography": "other"})
    assert problems


def test_listing_names_are_cleaned_to_the_brand():
    assert prospect.clean_company_name("The Skin Story - Best Indian Brand for Skin Care Products") == "The Skin Story"
    assert prospect.clean_company_name("Glow | Organic Skincare Mumbai") == "Glow"
    assert prospect.clean_company_name("Café Mondegar – Colaba") == "Café Mondegar"
    assert prospect.clean_company_name("Coca-Cola Store") == "Coca-Cola Store"  # a hyphen inside a word stays
    assert prospect.clean_company_name("  Plain   Name ") == "Plain Name"


async def test_the_lead_gets_the_cleaned_name(env):
    deps = _deps([_row("Glow Co - Best Skincare Brand in Mumbai", "https://glowco.in")],
                 handles={"https://glowco.in": "https://www.instagram.com/glowco/"},
                 profiles={"glowco": _profile()})
    job = _job()
    await prospect.run(job, deps)
    assert store.get_lead(job.results[0]["lead_id"])["company"] == "Glow Co"


def test_guess_industry():
    assert prospect.guess_industry("rooftop restaurant") == "restaurants_fnb"
    assert prospect.guess_industry("luxury real estate developer") == "real_estate"
    assert prospect.guess_industry("IELTS coaching") == "edtech_coaching"
    assert prospect.guess_industry("something else") == "d2c_ecommerce"


def test_suggestion_picks_the_most_severe_phrased_finding_and_passes_copy_rules():
    from outreach import rules

    findings = [{"severity": "low", "label": "Thin or empty bio"},
                {"severity": "high", "label": "Inactive account"},
                {"severity": "medium", "label": "Unknown label"}]
    hint = suggest.suggest_observation(findings)
    assert hint["from_label"] == "Inactive account"
    assert suggest.suggest_observation([]) == {"text": "", "from_label": ""}
    for phrase in suggest.PHRASES.values():
        assert rules.text_problems(phrase, field="o", allowed=set()) == []
        assert len(phrase.split()) <= suggest.MAX_WORDS


def test_throttle_reports_how_long_to_wait():
    now = [1000.0]
    th = InstagramThrottle(min_interval=0, max_per_hour=2, clock=lambda: now[0], sleep=lambda s: None)
    assert th.seconds_until_free() == 0
    th.acquire()
    th.acquire()
    assert th.seconds_until_free() == pytest.approx(3600)
    now[0] += 3000
    assert th.seconds_until_free() == pytest.approx(600)
    th.trip()
    assert th.seconds_until_free() == pytest.approx(3600)


# ---------------------------------------------------------------- routes

def test_start_route_validates_and_refuses_a_second_run(env, monkeypatch):
    client = client_with_key(monkeypatch)
    started = []

    def fake_start(params, deps=None):
        if started:
            raise prospect.Busy("already going")
        started.append(params)
        return {"id": "x", "state": "running"}

    monkeypatch.setattr(prospect, "start", fake_start)
    r = client.post("/api/find-leads/start", json={"niche": "", "city": ""})
    assert r.status_code == 422 and r.json()["detail"]["problems"]
    r = client.post("/api/find-leads/start", json={"niche": "skincare brand", "city": "Mumbai", "target": 5})
    assert r.status_code == 200 and started[0]["target"] == 5
    r = client.post("/api/find-leads/start", json={"niche": "skincare brand", "city": "Mumbai"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "find_leads_running"


def test_status_and_cancel_routes(env, monkeypatch):
    client = client_with_key(monkeypatch)
    monkeypatch.setattr(prospect, "_current", None)
    assert client.get("/api/find-leads/status").json() == {"job": None}
    assert client.post("/api/find-leads/cancel").json()["cancelled"] is False
    assert client.get("/api/find-leads/guess-industry", params={"niche": "dental clinic"}).json() == {
        "industry": "healthcare_aesthetics"}


def test_find_leads_routes_need_the_api_key(env, monkeypatch):
    client = client_with_key(monkeypatch)
    for method, path in (("get", "/api/find-leads/status"), ("post", "/api/find-leads/cancel"),
                         ("get", "/api/outreach/leads.csv")):
        r = getattr(client, method)(path, headers={"X-API-Key": "wrong"})
        assert r.status_code == 401, path


def test_csv_export_lists_leads_and_neutralises_formulas(env, monkeypatch):
    client = client_with_key(monkeypatch)
    service.create_from_payload({"company": "=HYPERLINK(\"x\")", "instagram_handle": "glowco",
                                 "email": "a@glowco.in", "industry": "d2c_ecommerce", "geography": "india",
                                 "source": "find_leads"})
    r = client.get("/api/outreach/leads.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    text = r.content.decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0].startswith("Lead ID,Company,Contact,Email")
    assert "'=HYPERLINK" in lines[1]
    assert "India" in lines[1] and "D2C e-commerce" in lines[1]


def test_audit_route_offers_a_suggested_observation(env, monkeypatch):
    client = client_with_key(monkeypatch)
    lead = service.create_from_payload({
        "company": "Glow Co", "instagram_handle": "glowco", "source": "find_leads",
        "auto_snapshot": {"platform": "instagram",
                          "profile": {"handle": "glowco", "analyzed": True, "followers": 12000},
                          "issues": [{"severity": "medium", "label": "No link in the bio", "detail": "x"}]},
    })
    body = client.get(f"/api/outreach/leads/{lead['id']}/audit").json()
    assert body["suggested_observation"]["from_label"] == "No link in the bio"
    assert body["suggested_observation"]["text"].startswith("there is no clickable link")
    assert body["manual"] is None  # nothing was saved for the owner
