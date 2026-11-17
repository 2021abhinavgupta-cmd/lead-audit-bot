"""
Outreach template engine (outreach/copy.py): day 1 and day 4 copy rendered
from a hand made audit, no AI. Pure functions only: no database, no network.
"""
import re
from datetime import date

import pytest

import config
from outreach import copy as oc
from outreach import leads, rules

TODAY = date(2026, 11, 17)
OBSERVATION = ("Your bio link goes to the homepage instead of the serum people keep asking about "
               "in the comments, and nobody from the brand has replied to those questions yet.")
OBSERVATION_35 = ("Your bio link goes to the homepage instead of the serum people keep asking about in "
                  "the comments, and nobody from the brand has replied to those questions yet, so "
                  "buyers are left waiting there.")
INDIAN_WORDS = ("india", "indian", "whatsapp", "crore", "lakh", "\N{INDIAN RUPEE SIGN}")


def _lead(**over) -> dict:
    lead = {"company": "Bloom Botanics", "contact_name": "Priya Sharma",
            "instagram_handle": "bloombotanics", "industry": "d2c_ecommerce", "geography": "india"}
    lead.update(over)
    return lead


def _finding(severity, label, detail) -> dict:
    return {"severity": severity, "label": label, "detail": detail, "why": "", "fix": ""}


FINDINGS = [
    _finding("low", "Highlights are out of date", "The highlight covers still show last season's range."),
    _finding("high", "Bio link goes to the homepage", "People asking about the serum land on the homepage "
                                                      "and have to search for it."),
    _finding("medium", "Comments left unanswered", "Questions under the reels about shipping have no reply."),
]


def _audit(**over) -> dict:
    audit = {
        "source": "manual", "auditor": "Claude", "audited_on": "2026-11-16",
        "brand_observation": OBSERVATION, "stat_choice": "",
        "numbers": {"followers": 18400, "following": 310, "posts_count": 412, "posts_last_30_days": 2,
                    "median_likes": 212.0, "median_comments": 9.0, "last_post_date": "2026-10-20",
                    "other": []},
        "findings": list(FINDINGS), "screenshots": [],
    }
    audit.update(over)
    return audit


def _numbers(**over) -> dict:
    numbers = dict(_audit()["numbers"])
    numbers.update(over)
    return numbers


def _allowed(lead=None, audit=None) -> set[str]:
    return oc.allowed_numbers_for(lead or _lead(), audit or _audit(), TODAY)


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", "", raising=False)
    monkeypatch.setattr(config, "OUTREACH_SIGN_OFF", "Kshitij", raising=False)
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True, raising=False)


# ---------------------------------------------------------------- day 1

def test_subject_is_brand_comma_one_thing_i_noticed():
    subject, _, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert subject == "Bloom Botanics, one thing I noticed"
    assert not rules.has_dash(subject)


def test_subject_drops_a_legal_suffix_from_the_brand():
    subject, _, _ = oc.render_day1(_lead(company="Bloom Botanics Pvt. Ltd."), _audit(), TODAY)
    assert subject == "Bloom Botanics, one thing I noticed"


def test_day1_body_shape():
    _, body, variant = oc.render_day1(_lead(), _audit(), TODAY)
    assert variant == "outreach-d1-india"
    assert body.startswith("Hi Priya,\n\n")
    assert "@bloombotanics" in body
    assert OBSERVATION in body
    assert "Your last post went up 28 days ago." in body
    assert oc.REVENUE_TIES["d2c_ecommerce"]["india"] in body
    assert oc.DAY1_ASK in body
    assert oc.DAY1_ASK == "Happy to send a quick breakdown of what I found, want it?"
    assert body.rstrip().endswith("\n\nKshitij")
    low = body.lower()
    assert "mmga" not in low
    assert not re.search(r"\bcall\b", low)
    assert "calendly" not in low
    assert "proof" not in low
    assert oc.copy_problems(*oc.render_day1(_lead(), _audit(), TODAY)[:2],
                            allowed=_allowed(), max_words=oc.DAY1_MAX_WORDS) == []


def test_greeting_falls_back_to_there():
    for name in ("", None, "   ", "J3nny", "Jean\N{HYPHEN}Luc"):
        _, body, _ = oc.render_day1(_lead(contact_name=name), _audit(), TODAY)
        assert body.startswith("Hi there,\n\n"), name
    _, body, _ = oc.render_day1(_lead(contact_name="dr. anil mehta"), _audit(), TODAY)
    assert body.startswith("Hi Dr. Mehta,\n\n")


def test_day1_at_most_100_words_for_every_industry_and_geography():
    assert len(OBSERVATION_35.split()) == 35
    # The longest stat sentence: likes and followers both large.
    numbers = _numbers(followers=488_200, median_likes=12_345.0, last_post_date=None,
                       posts_last_30_days=None)
    audit = _audit(brand_observation=OBSERVATION_35, numbers=numbers, stat_choice="typical_likes")
    for industry in leads.INDUSTRIES:
        for geography in ("india", "uae", "uk_sg"):
            lead = _lead(industry=industry, geography=geography, contact_name="Priyamvada Sharma")
            subject, body, _ = oc.render_day1(lead, audit, TODAY)
            assert len(body.split()) <= 100, (industry, geography, len(body.split()))
            assert oc.copy_problems(subject, body, allowed=_allowed(lead, audit),
                                    max_words=oc.DAY1_MAX_WORDS) == [], (industry, geography)


def _every_rendered():
    for industry in leads.INDUSTRIES:
        for geography in ("india", "uae", "uk_sg"):
            lead = _lead(industry=industry, geography=geography)
            for choice in ("last_post", "posts_30d", "typical_likes", "followers"):
                subject, body, variant = oc.render_day1(lead, _audit(stat_choice=choice), TODAY)
                yield lead, "day1", subject, body
            subject4, body4 = oc.render_day4(lead, _audit(), subject)
            yield lead, "day4", subject4, body4


def test_no_dash_anywhere_in_any_rendered_variant():
    for lead, kind, subject, body in _every_rendered():
        assert not rules.has_dash(subject), (lead, kind)
        assert not rules.has_dash(body), (lead, kind)
        assert oc.copy_problems(subject, body, allowed=_allowed(lead),
                                max_words=oc.DAY1_MAX_WORDS if kind == "day1" else None) == [], (lead, kind)


def test_uae_and_uk_sg_variants_have_no_indian_references():
    for lead, kind, subject, body in _every_rendered():
        if lead["geography"] == "india":
            continue
        text = (subject + "\n" + body).lower()
        for word in INDIAN_WORDS:
            assert not re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text), (lead, kind, word)
    for industry, ties in oc.REVENUE_TIES.items():
        for word in INDIAN_WORDS:
            assert word not in ties["intl"].lower(), (industry, word)


def test_intl_variant_for_uae_and_uk_sg():
    for geography in ("uae", "uk_sg"):
        _, body, variant = oc.render_day1(_lead(geography=geography), _audit(), TODAY)
        assert variant == "outreach-d1-intl"
        assert oc.REVENUE_TIES["d2c_ecommerce"]["intl"] in body


def test_india_variant_mentions_india():
    for industry in leads.INDUSTRIES:
        _, body, variant = oc.render_day1(_lead(industry=industry), _audit(), TODAY)
        assert variant == "outreach-d1-india"
        assert re.search(r"\bindian?\b", body.lower()), industry


def test_revenue_ties_cover_every_industry_exactly():
    assert set(oc.REVENUE_TIES) == set(leads.INDUSTRIES)
    assert oc.REVENUE_TIES["healthcare_aesthetics"]["intl"] == (
        "Most new patients message a clinic before they book, so a gap like this usually shows up as "
        "appointments that never get booked.")
    for ties in oc.REVENUE_TIES.values():
        assert set(ties) == {"india", "intl"}


def test_other_geography_cannot_render():
    with pytest.raises(ValueError):
        oc.variant_for("other")
    with pytest.raises(ValueError):
        oc.variant_for("")
    with pytest.raises(ValueError):
        oc.render_day1(_lead(geography="other"), _audit(), TODAY)
    assert oc.variant_for("india") == "outreach-d1-india"
    assert oc.variant_for("uae") == "outreach-d1-intl"
    assert oc.variant_for("uk_sg") == "outreach-d1-intl"


def test_unknown_industry_cannot_render():
    with pytest.raises(ValueError):
        oc.render_day1(_lead(industry="b2b"), _audit(), TODAY)


def test_missing_observation_or_stat_is_reported():
    assert oc.REQUIRED_VARS == ("brand_name", "instagram_handle", "brand_observation", "instagram_stat")
    empty_numbers = {"followers": None, "posts_last_30_days": None, "median_likes": None,
                     "last_post_date": None, "other": []}
    assert oc.missing_vars(_lead(), _audit(brand_observation="  "), TODAY) == ["brand_observation"]
    assert oc.missing_vars(_lead(), _audit(numbers=empty_numbers), TODAY) == ["instagram_stat"]
    assert oc.missing_vars(_lead(), None, TODAY) == ["brand_observation", "instagram_stat"]
    assert oc.missing_vars(_lead(company="", instagram_handle=""), _audit(), TODAY) == [
        "brand_name", "instagram_handle"]
    with pytest.raises(ValueError, match="brand_observation"):
        oc.render_day1(_lead(), _audit(brand_observation=""), TODAY)


def test_missing_vars_empty_when_complete():
    assert oc.missing_vars(_lead(), _audit(), TODAY) == []


def test_stat_uses_only_recorded_numbers():
    options = dict(oc.stat_options(_audit(), TODAY))
    assert list(options) == ["last_post", "posts_30d", "typical_likes", "followers"]
    assert options["last_post"] == "Your last post went up 28 days ago"
    assert options["posts_30d"] == "Only 2 posts went up in the past month"
    assert options["typical_likes"] == "A typical post gets about 212 likes from 18,400 followers"
    assert options["followers"] == "Your page has 18,400 followers"
    allowed = _allowed()
    for sentence in options.values():
        assert rules.number_problems(sentence, allowed) == [], sentence
    # Only the recorded numbers (and the days derived from the recorded date).
    assert rules.numbers_in(" ".join(options.values())) == {"28", "2", "212", "18400"}
    # Without the derived day count the last post sentence would not pass.
    plain = rules.allowed_numbers(_audit()["numbers"], brand="Bloom Botanics", handle="bloombotanics")
    assert rules.number_problems(options["last_post"], plain)


def test_stat_rules_thresholds():
    # A recent post (under 21 days) and regular posting (4 or more) give no such stat.
    audit = _audit(numbers=_numbers(last_post_date="2026-11-01", posts_last_30_days=4))
    assert [k for k, _ in oc.stat_options(audit, TODAY)] == ["typical_likes", "followers"]
    audit = _audit(numbers=_numbers(last_post_date="2026-10-27", posts_last_30_days=3))
    assert [k for k, _ in oc.stat_options(audit, TODAY)] == ["last_post", "posts_30d", "typical_likes",
                                                              "followers"]
    one = dict(oc.stat_options(_audit(numbers=_numbers(posts_last_30_days=1)), TODAY))
    assert one["posts_30d"] == "Only 1 post went up in the past month"
    none = dict(oc.stat_options(_audit(numbers=_numbers(posts_last_30_days=0)), TODAY))
    assert none["posts_30d"] == "Nothing new went up in the past month"
    # Likes rounded half up, like rules.allowed_numbers does.
    half = dict(oc.stat_options(_audit(numbers=_numbers(median_likes=12.5)), TODAY))
    assert half["typical_likes"] == "A typical post gets about 13 likes from 18,400 followers"
    assert rules.number_problems(half["typical_likes"], _allowed(audit=_audit(
        numbers=_numbers(median_likes=12.5)))) == []
    # No numbers, no stats.
    assert oc.stat_options(_audit(numbers={}), TODAY) == []
    assert oc.stat_options(None, TODAY) == []


def test_stat_choice_respected_and_falls_back_to_first_available():
    assert oc.instagram_stat(_audit(stat_choice="followers"), TODAY) == "Your page has 18,400 followers"
    assert oc.instagram_stat(_audit(stat_choice=""), TODAY) == "Your last post went up 28 days ago"
    # last_post chosen but the page posted recently: falls back to the first available.
    audit = _audit(stat_choice="last_post", numbers=_numbers(last_post_date="2026-11-10"))
    assert oc.instagram_stat(audit, TODAY) == "Only 2 posts went up in the past month"
    assert oc.instagram_stat(_audit(numbers={}), TODAY) == ""
    _, body, _ = oc.render_day1(_lead(), _audit(stat_choice="typical_likes"), TODAY)
    assert "A typical post gets about 212 likes from 18,400 followers." in body


def test_proof_line_only_when_configured_and_word_for_word(monkeypatch):
    _, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    line = "I helped a Pune skincare label answer DMs within the hour."
    assert line not in body
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", line)
    _, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert f"{line}\n\n{oc.DAY1_ASK}" in body
    assert oc.copy_problems("Bloom Botanics, one thing I noticed", body, allowed=_allowed(),
                            max_words=oc.DAY1_MAX_WORDS) == []
    # The 100 word limit still applies with the proof line in.
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE",
                        "Last month I helped a skincare label in Pune get its DM enquiries answered within "
                        "the hour.")
    _, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert any("at most 100 words" in p for p in oc.copy_problems(
        "s", body, allowed=_allowed(), max_words=oc.DAY1_MAX_WORDS))
    # A number in the proof line is the owner's own, allowed; a claim is not.
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", "I helped 2 clinics in Pune reply to every DM.")
    _, body, _ = oc.render_day1(_lead(), _audit(numbers=_numbers(posts_last_30_days=None)), TODAY)
    assert oc.copy_problems("s", body, allowed=_allowed(audit=_audit(numbers=_numbers(posts_last_30_days=None))),
                            max_words=None) == []
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", "Clients see 3x more DMs.")
    _, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert any("claim" in p for p in oc.copy_problems("s", body, allowed=_allowed(), max_words=None))


def test_social_proof_line_never_used(monkeypatch):
    monkeypatch.setattr(config, "SOCIAL_PROOF_LINE", "I did this for two dental clinics in Pune last month.")
    _, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert "dental clinics" not in body
    _, body4 = oc.render_day4(_lead(), _audit(), "x")
    assert "dental clinics" not in body4


def test_rendered_values_are_plain_text_and_one_line():
    lead = _lead(company="Bloom & Co\n<b>", contact_name="Priya")
    subject, body, _ = oc.render_day1(lead, _audit(brand_observation="Line one\r\nline two & <more>"), TODAY)
    assert subject == "Bloom & Co <b>, one thing I noticed"
    assert "\n" not in subject and "\r" not in subject
    assert "Line one line two & <more>" in body
    assert "&amp;" not in body


# ---------------------------------------------------------------- day 4

def _points(body: str) -> list[str]:
    return re.findall(r"(?m)^(\d)\. (.*)$", body)


def test_day4_subject_is_re_original_and_body_has_3_to_5_numbered_points():
    original = "Bloom Botanics, one thing I noticed"
    eight = [_finding(sev, f"Finding {name}", f"Detail {name}.") for sev, name in (
        ("low", "alpha"), ("medium", "bravo"), ("high", "charlie"), ("low", "delta"),
        ("high", "echo"), ("medium", "foxtrot"), ("medium", "golf"), ("low", "hotel"))]
    subject, body = oc.render_day4(_lead(), _audit(findings=eight), original)
    assert subject == "Re: Bloom Botanics, one thing I noticed"
    points = _points(body)
    assert [n for n, _ in points] == ["1", "2", "3", "4", "5"]
    assert [t for _, t in points] == ["Finding charlie. Detail charlie.", "Finding echo. Detail echo.",
                                      "Finding bravo. Detail bravo.", "Finding foxtrot. Detail foxtrot.",
                                      "Finding golf. Detail golf."]
    _, body = oc.render_day4(_lead(), _audit(), original)
    assert [t for _, t in _points(body)] == [
        "Bio link goes to the homepage. People asking about the serum land on the homepage and have "
        "to search for it.",
        "Comments left unanswered. Questions under the reels about shipping have no reply.",
        "Highlights are out of date. The highlight covers still show last season's range.",
    ]
    # Already a reply subject: not doubled.
    assert oc.render_day4(_lead(), _audit(), "Re: " + original)[0] == "Re: " + original


def test_day4_needs_three_findings():
    with pytest.raises(ValueError, match="at least 3 findings"):
        oc.render_day4(_lead(), _audit(findings=FINDINGS[:2]), "s")


def test_day4_body_text():
    _, body = oc.render_day4(_lead(), _audit(), "Bloom Botanics, one thing I noticed")
    assert body.startswith("Hi Priya,\n\n")
    assert "Just following up on this, sending over the breakdown regardless so it's useful either way." in body
    assert "The full audit is attached as a PDF." in body
    assert "If you want to talk about fixing any of this, happy to connect." in body
    assert body.rstrip().endswith("\n\nKshitij")
    assert oc.copy_problems("Re: x", body, allowed=_allowed(), max_words=None) == []


def test_day4_without_pdf_stands_on_its_own(monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", False)
    _, body = oc.render_day4(_lead(), _audit(), "s")
    assert "PDF" not in body and "attached" not in body
    assert len(_points(body)) == 3
    _, body = oc.render_day4(_lead(), _audit(), "s", attach_pdf=True)
    assert "The full audit is attached as a PDF." in body


def test_day4_list_markers_are_not_unrecorded_numbers():
    five = [_finding("high", f"Point {c}", f"Detail {c}.") for c in "abcde"]
    _, body = oc.render_day4(_lead(), _audit(findings=five, numbers={}), "s")
    assert oc.copy_problems("s", body, allowed=set(), max_words=None) == []
    # ...but a 5 inside the text still is.
    assert oc.copy_problems("s", body + "\nWe saw 5 issues.", allowed=set(), max_words=None)


# ---------------------------------------------------------------- copy_problems

def test_copy_problems_catches_pricing_caps_subject_emoji_and_banned_phrases():
    allowed = _allowed()
    ok_subject = "Bloom Botanics, one thing I noticed"
    _, ok_body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert oc.copy_problems(ok_subject, ok_body, allowed=allowed, max_words=100) == []

    def has(problems, word):
        return any(word in p.lower() for p in problems), problems

    found, p = has(oc.copy_problems(ok_subject, ok_body + "\nOur pricing is fair.", allowed=allowed,
                                    max_words=None), "pricing")
    assert found, p
    found, p = has(oc.copy_problems("BLOOM BOTANICS, ONE THING I NOTICED", ok_body, allowed=allowed,
                                    max_words=None), "all caps")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, ok_body + " \N{SPARKLES}", allowed=allowed, max_words=None),
                   "emoji")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "Act now, click here.", allowed=allowed, max_words=None),
                   "banned phrase")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "We are a full service agency.", allowed=allowed,
                                    max_words=None), "banned phrase")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "Brands like yours see 3x more orders.", allowed=allowed,
                                    max_words=None), "claim")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject + " \N{EN DASH} hi", ok_body, allowed=allowed, max_words=None),
                   "dash")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, ok_body + " You have 99 posts.", allowed=allowed,
                                    max_words=None), "99")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, " ".join(["word"] * 101), allowed=allowed, max_words=100),
                   "101 words")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "Hi {{first_name}},", allowed=allowed, max_words=None),
                   "placeholder")
    assert found, p
    found, p = has(oc.copy_problems("", "", allowed=allowed, max_words=None), "empty")
    assert found, p
