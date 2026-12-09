"""Google/web fallback for a missing Instagram link, and the Find leads override."""
from scrapers.social import discover
from outreach import prospect


def _r(url, title=""):
    return {"href": url, "title": title}


def test_picks_a_profile_whose_handle_matches_the_business():
    res = [_r("https://www.instagram.com/p/abc/", "Glow Co post"),
           _r("https://www.instagram.com/glowco.official/", "Glow Co (@glowco.official)")]
    assert discover.pick_instagram_from_results("Glow Co", res) == "https://www.instagram.com/glowco.official/"


def test_rejects_posts_reels_and_unrelated_accounts():
    res = [_r("https://www.instagram.com/reel/xyz/", "Glow Co"),
           _r("https://www.instagram.com/someoneelse/", "Totally different shop"),
           _r("https://www.instagram.com/explore/tags/glow/", "Glow")]
    assert discover.pick_instagram_from_results("Glow Co", res) == ""


def _boom(q):
    raise RuntimeError("network")


def test_search_never_raises_and_empty_name_is_empty():
    assert discover.search_instagram_handle("Glow Co", "Mumbai", search=_boom, browser_search=_boom) == ""
    assert discover.search_instagram_handle("", "Mumbai", search=_boom, browser_search=_boom) == ""


def test_search_query_includes_name_and_city():
    seen = []
    discover.search_instagram_handle("Glow Co", "Pune", search=lambda q: [], browser_search=lambda q: seen.append(q) or [])
    assert seen == ["Glow Co Pune instagram"]


def test_google_browser_result_wins_and_ddg_is_not_asked():
    google = [_r("https://www.instagram.com/glowco/", "Glow Co")]
    assert discover.search_instagram_handle("Glow Co", "Pune", search=_boom,
                                            browser_search=lambda q: google) == "https://www.instagram.com/glowco/"


def test_a_google_block_pauses_browser_searches(monkeypatch):
    import time
    monkeypatch.setattr(discover, "_google_blocked_until", time.time() + 600)
    try:
        discover.google_search_in_browser("anything")
        raised = False
    except RuntimeError as e:
        raised = "paused" in str(e)
    assert raised


def test_falls_back_to_ddg_when_google_blocks_or_finds_nothing():
    ddg = [_r("https://www.instagram.com/glowco/", "Glow Co")]
    assert discover.search_instagram_handle("Glow Co", "Pune", search=lambda q: ddg,
                                            browser_search=_boom) == "https://www.instagram.com/glowco/"
    assert discover.search_instagram_handle("Glow Co", "Pune", search=lambda q: ddg,
                                            browser_search=lambda q: []) == "https://www.instagram.com/glowco/"


def test_override_param_lowers_the_score_floor():
    base = {"niche": "skincare", "city": "Mumbai", "min_score": 4}
    p, _ = prospect.clean_params(base)
    assert p["override"] is False and p["min_score"] == 4
    p, _ = prospect.clean_params({**base, "override": True})
    assert p["override"] is True and p["min_score"] == 1
