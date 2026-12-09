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

TIES = {
    "d2c_ecommerce": {
        "india": "For an Indian brand that sells online, a gap like this can mean orders that would start in "
                 "your DMs or on WhatsApp never happen.",
        "intl": "For a brand that sells on Instagram, a gap like this can mean orders that would start in your "
                "DMs never happen.",
    },
    "healthcare_aesthetics": {
        "india": "For a healthcare brand in India, a gap like this can mean people who might have messaged "
                 "to ask or book never get in touch.",
        "intl": "For a healthcare brand, a gap like this can mean people who might have messaged to ask or "
                "book never get in touch.",
    },
    "real_estate": {
        "india": "For a property business in India, a gap like this can mean enquiries that never turn into "
                 "site visits.",
        "intl": "For a property business, a gap like this can mean enquiries that never turn into viewings.",
    },
    "restaurants_fnb": {
        "india": "For a restaurant in India, a gap like this can mean orders and table bookings that never come "
                 "your way.",
        "intl": "For a restaurant, a gap like this can mean orders and table bookings that never come your way.",
    },
    "edtech_coaching": {
        "india": "For an institute or coach in India, a gap like this can mean admission enquiries that never "
                 "come in.",
        "intl": "For a course or coaching business, a gap like this can mean student enquiries that never "
                "come in.",
    },
}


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


@pytest.mark.parametrize("company,brand", [
    ("Bloom Botanics Pvt. Ltd.", "Bloom Botanics"),
    ("Bloom Botanics Private Limited", "Bloom Botanics"),
    ("Bloom FZ-LLC", "Bloom"),
    ("Bloom FZ LLC", "Bloom"),
    ("Bloom FZCO", "Bloom"),
    ("Bloom FZ-CO", "Bloom"),
    ("Bloom Co. Ltd", "Bloom"),
    ("Bloom LLP", "Bloom"),
    ("The Limited", "The Limited"),
    ("Limited", "Limited"),
    ("Bloom & Co", "Bloom & Co"),
    ("Taco Ltd", "Taco"),
    ("Bloom LLC.", "Bloom"),
    ("Bloom L.L.C.", "Bloom"),
    ("Bloom DMCC", "Bloom"),
    ("Bloom Trading DMCC", "Bloom Trading"),
    ("Bloom Ltd Co", "Bloom"),
    ("Bloom Ltd. Co.", "Bloom"),
    ("Pvt Ltd", "Pvt Ltd"),
    ("Pvt. Ltd.", "Pvt. Ltd."),
    ("Private Limited", "Private Limited"),
    ("Bloom Private Ltd", "Bloom"),
    ("Bloom Private Ltd.", "Bloom"),
])
def test_brand_drops_a_legal_suffix(company, brand):
    assert oc.brand_name(_lead(company=company)) == brand


def test_day1_body_shape(monkeypatch):
    monkeypatch.setattr(oc.config, "OUTREACH_DAY1_ATTACH_PDF", False)  # the brief's original day 1 (no PDF)
    subject, body, variant = oc.render_day1(_lead(), _audit(), TODAY)
    assert variant == "outreach-d1-india"
    assert body.startswith("Hi Priya,\n\nI had a proper look at @bloombotanics recently. ")
    assert OBSERVATION in body
    assert "Your last post went up on 20 October." in body
    assert TIES["d2c_ecommerce"]["india"] in body
    assert oc.DAY1_ASK in body
    assert oc.DAY1_ASK == "Happy to send a quick breakdown of what I found, want it?"
    assert body.rstrip().endswith("\n\nKshitij")
    low = body.lower()
    assert "mmga" not in low
    assert not re.search(r"\bcall\b", low)
    assert "calendly" not in low
    assert "proof" not in low
    assert "days ago" not in low
    assert oc.copy_problems(subject, body, allowed=_allowed()) == []


def test_greeting_falls_back_to_there():
    for name in ("", None, "   ", "J3nny", "Jean\N{HYPHEN}Luc", "Info", "info team", "Team Bloom",
                 "Marketing", "ADMIN", "hello", "Sales Desk", "Support", "Contact", "Office Manager",
                 "Customer Care", "Care Team", "Reception", "Enquiries", "Enquiry Desk", "Accounts",
                 "Bookings", "Booking Team", "HR", "Careers", "Billing", "Orders", "Help Desk", "Desk",
                 "Frontdesk"):
        _, body, _ = oc.render_day1(_lead(contact_name=name), _audit(), TODAY)
        assert body.startswith("Hi there,\n\n"), name
    _, body, _ = oc.render_day1(_lead(contact_name="dr. anil mehta"), _audit(), TODAY)
    assert body.startswith("Hi Dr. Mehta,\n\n")
    _, body, _ = oc.render_day1(_lead(contact_name="PRIYA"), _audit(), TODAY)
    assert body.startswith("Hi Priya,\n\n")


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
            assert oc.copy_problems(subject, body, allowed=_allowed(lead, audit)) == [], (industry, geography)


def test_day1_over_100_words_cannot_render(monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", " ".join(["Plain"] * 30) + ".")
    with pytest.raises(ValueError, match="at most 100"):
        oc.render_day1(_lead(), _audit(), TODAY)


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
                                numbered_points=(kind == "day4")) == [], (lead, kind)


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
        assert TIES["d2c_ecommerce"]["intl"] in body


def test_india_variant_mentions_india():
    for industry in leads.INDUSTRIES:
        _, body, variant = oc.render_day1(_lead(industry=industry), _audit(), TODAY)
        assert variant == "outreach-d1-india"
        assert re.search(r"\bindian?\b", body.lower()), industry


def test_revenue_ties_are_the_approved_claim_free_lines():
    assert oc.REVENUE_TIES == TIES
    for ties in TIES.values():
        for tie in ties.values():
            # no digits at all, so no number exemption is needed
            assert not re.search(r"\d", tie)
            assert rules.text_problems(tie, field="tie", allowed=set()) == []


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
    assert options["last_post"] == "Your last post went up on 20 October"
    assert options["posts_30d"] == "Only 2 posts went up in the month before I looked"
    assert options["typical_likes"] == "A typical post gets about 212 likes from 18,400 followers"
    assert options["followers"] == "Your page has 18,400 followers"
    # Every number in every stat is a recorded one: no derived count is needed.
    plain = rules.allowed_numbers(_audit()["numbers"], brand="Bloom Botanics", handle="bloombotanics")
    for sentence in options.values():
        assert rules.number_problems(sentence, plain) == [], sentence
    assert not any("days" in s for s in options.values())


def test_last_post_in_an_earlier_year_names_the_year():
    audit = _audit(numbers=_numbers(last_post_date="2025-12-20"))
    stat = dict(oc.stat_options(audit, date(2026, 1, 20)))["last_post"]
    assert stat == "Your last post went up on 20 December 2025"
    assert rules.number_problems(stat, oc.allowed_numbers_for(_lead(), audit, date(2026, 1, 20))) == []


def test_stat_rules_thresholds():
    # A recent post (under 21 days) and regular posting (4 or more) give no such stat.
    audit = _audit(numbers=_numbers(last_post_date="2026-11-01", posts_last_30_days=4))
    assert [k for k, _ in oc.stat_options(audit, TODAY)] == ["typical_likes", "followers"]
    audit = _audit(numbers=_numbers(last_post_date="2026-10-27", posts_last_30_days=3))
    assert [k for k, _ in oc.stat_options(audit, TODAY)] == ["last_post", "posts_30d", "typical_likes",
                                                              "followers"]
    one = dict(oc.stat_options(_audit(numbers=_numbers(posts_last_30_days=1)), TODAY))
    assert one["posts_30d"] == "Only 1 post went up in the month before I looked"
    none = dict(oc.stat_options(_audit(numbers=_numbers(posts_last_30_days=0)), TODAY))
    assert none["posts_30d"] == "Nothing new went up in the month before I looked"
    # Likes rounded half up, like rules.allowed_numbers does.
    half_audit = _audit(numbers=_numbers(median_likes=12.5))
    half = dict(oc.stat_options(half_audit, TODAY))
    assert half["typical_likes"] == "A typical post gets about 13 likes from 18,400 followers"
    assert rules.number_problems(half["typical_likes"], _allowed(audit=half_audit)) == []
    # No numbers, no stats.
    assert oc.stat_options(_audit(numbers={}), TODAY) == []
    assert oc.stat_options(None, TODAY) == []


def test_stat_choice_respected_and_falls_back_to_first_available():
    assert oc.instagram_stat(_audit(stat_choice="followers"), TODAY) == "Your page has 18,400 followers"
    assert oc.instagram_stat(_audit(stat_choice=""), TODAY) == "Your last post went up on 20 October"
    # last_post chosen but the page posted recently: falls back to the first available.
    audit = _audit(stat_choice="last_post", numbers=_numbers(last_post_date="2026-11-10"))
    assert oc.instagram_stat(audit, TODAY) == "Only 2 posts went up in the month before I looked"
    assert oc.instagram_stat(_audit(numbers={}), TODAY) == ""
    _, body, _ = oc.render_day1(_lead(), _audit(stat_choice="typical_likes"), TODAY)
    assert "A typical post gets about 212 likes from 18,400 followers." in body


def test_allowed_numbers_include_the_audit_date():
    allowed = _allowed()
    assert "date:2026-11-16" in allowed
    assert rules.number_problems("As of 16 November the bio is unchanged.", allowed) == []


def test_proof_line_only_when_configured_and_word_for_word(monkeypatch):
    monkeypatch.setattr(oc.config, "OUTREACH_DAY1_ATTACH_PDF", False)  # the brief's original day 1 (no PDF)
    _, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    line = "I helped a Pune skincare label answer DMs within the hour."
    assert line not in body
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", line)
    subject, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert f"{line}\n\n{oc.DAY1_ASK}" in body
    assert oc.copy_problems(subject, body, allowed=_allowed()) == []


def test_proof_line_is_exempt_from_the_claim_check_and_its_numbers_stay_inside_it(monkeypatch):
    audit = _audit(numbers=_numbers(posts_last_30_days=None), stat_choice="followers")
    allowed = _allowed(audit=audit)
    assert "2" not in allowed and "3" not in allowed
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", "Clients I worked with saw 3x more DMs in 2 weeks.")
    subject, body, _ = oc.render_day1(_lead(), audit, TODAY)
    assert "saw 3x more DMs in 2 weeks." in body
    assert oc.copy_problems(subject, body, allowed=allowed) == []
    # The proof line's numbers do not unlock the same numbers elsewhere...
    bad = oc.render_day1(_lead(), dict(audit, brand_observation="You posted 2 reels."), TODAY)[1]
    assert any("number 2 " in p for p in oc.copy_problems(subject, bad, allowed=allowed))
    # ...and a claim outside the proof line is still caught.
    bad = oc.render_day1(_lead(), dict(audit, brand_observation="Reels get 3x reach."), TODAY)[1]
    assert any("claim" in p for p in oc.copy_problems(subject, bad, allowed=allowed))
    # The other rules still apply inside the proof line.
    monkeypatch.setattr(config, "OUTREACH_PROOF_LINE", "Our pricing is fair \N{EN DASH} ask anyone.")
    subject, body, _ = oc.render_day1(_lead(), audit, TODAY)
    problems = oc.copy_problems(subject, body, allowed=allowed)
    assert any("pricing" in p for p in problems) and any("dash" in p for p in problems), problems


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

def _points(body: str) -> list[tuple[str, str]]:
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


def test_day4_label_ending_in_a_question_or_exclamation_mark_gets_no_extra_full_stop():
    findings = [_finding("high", "Where do people buy?", "The bio has no shop link."),
                _finding("medium", "No reels this month!", "Only photos went up."),
                _finding("low", "Highlights are out of date...", "The covers show last season.")]
    _, body = oc.render_day4(_lead(), _audit(findings=findings), "s")
    assert [t for _, t in _points(body)] == [
        "Where do people buy? The bio has no shop link.",
        "No reels this month! Only photos went up.",
        "Highlights are out of date. The covers show last season.",
    ]
    assert "?." not in body and "!." not in body


def test_day4_bare_label_with_a_question_mark_keeps_it():
    findings = [_finding("high", "Where do people buy?", _long("a", 60)),
                _finding("medium", "Why so quiet!", _long("b", 60)),
                _finding("low", "Old highlights", _long("c", 60))]
    _, body = oc.render_day4(_lead(), _audit(findings=findings), "s")
    lines = [t for _, t in _points(body)]
    assert "?." not in body and "!." not in body
    assert lines[-1] == "Old highlights."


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
    assert oc.copy_problems("Re: x", body, allowed=_allowed(), numbered_points=True) == []


def test_day4_without_pdf_stands_on_its_own(monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", False)
    _, body = oc.render_day4(_lead(), _audit(), "s")
    assert "PDF" not in body and "attached" not in body
    assert len(_points(body)) == 3
    _, body = oc.render_day4(_lead(), _audit(), "s", attach_pdf=True)
    assert "The full audit is attached as a PDF." in body


def _long(name: str, words: int) -> str:
    return " ".join([name] + ["plain"] * (words - 2) + ["end."])


def test_day4_drops_points_first_then_details_from_the_bottom():
    five = [_finding("high", f"Point {c} label", _long(f"Detail{c}", 20)) for c in "abcde"]
    _, body = oc.render_day4(_lead(), _audit(findings=five), "s")
    assert len(body.split()) <= oc.DAY4_MAX_WORDS == 100
    points = [t for _, t in _points(body)]
    # Points 4 and 5 go first; then point 3 loses its detail (never cut mid sentence).
    assert points == ["Point a label. " + _long("Detaila", 20),
                      "Point b label. " + _long("Detailb", 20),
                      "Point c label."]
    assert oc.copy_problems("s", body, allowed=set(), numbered_points=True) == []


def test_day4_keeps_details_when_dropping_points_is_enough():
    labels = [_long(f"Label{c}", 15) for c in "abcde"]
    five = [_finding("high", label, "Short detail.") for label in labels]
    _, body = oc.render_day4(_lead(), _audit(findings=five), "s")
    assert len(body.split()) <= 100
    assert [t for _, t in _points(body)] == [label + " Short detail." for label in labels[:3]]


def test_day4_short_findings_keep_all_five_points_with_details():
    _, body = oc.render_day4(_lead(), _audit(findings=[_finding("high", f"Point {c}", f"Detail {c}.")
                                                       for c in "abcde"]), "s")
    assert [t for _, t in _points(body)] == [f"Point {c}. Detail {c}." for c in "abcde"]


def test_day4_raises_when_three_labels_are_over_the_limit():
    three = [_finding("high", _long(f"Label{c}", 25), "Short detail.") for c in "abc"]
    with pytest.raises(ValueError, match=r"the day 4 breakdown is \d+ words, at most 100; shorten the finding "
                                         r"labels"):
        oc.render_day4(_lead(), _audit(findings=three), "s")


def test_day4_list_markers_are_exempt_only_when_flagged():
    five = [_finding("high", f"Point {c}", f"Detail {c}.") for c in "abcde"]
    _, body = oc.render_day4(_lead(), _audit(findings=five, numbers={}), "s")
    assert oc.copy_problems("s", body, allowed=set(), numbered_points=True) == []
    assert any("number 5 " in p for p in oc.copy_problems("s", body, allowed=set()))
    # A 5 inside the text is still checked with the flag on.
    assert oc.copy_problems("s", body + "\nWe saw 5 issues.", allowed=set(), numbered_points=True)


# ---------------------------------------------------------------- copy_problems

def test_copy_problems_default_word_limit_is_100():
    assert oc.copy_problems("s", " ".join(["word"] * 100), allowed=set()) == []
    assert any("101 words" in p for p in oc.copy_problems("s", " ".join(["word"] * 101), allowed=set()))
    assert oc.copy_problems("s", " ".join(["word"] * 101), allowed=set(), max_words=None) == []


def test_copy_problems_catches_pricing_caps_subject_emoji_and_banned_phrases():
    allowed = _allowed()
    ok_subject = "Bloom Botanics, one thing I noticed"
    _, ok_body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert oc.copy_problems(ok_subject, ok_body, allowed=allowed) == []

    def has(problems, word):
        return any(word in p.lower() for p in problems), problems

    found, p = has(oc.copy_problems(ok_subject, ok_body + "\nOur pricing is fair.", allowed=allowed), "pricing")
    assert found, p
    found, p = has(oc.copy_problems("BLOOM BOTANICS, ONE THING I NOTICED", ok_body, allowed=allowed),
                   "all caps")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, ok_body + " \N{SPARKLES}", allowed=allowed), "emoji")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "Act now, click here.", allowed=allowed), "banned phrase")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "We are a full service agency.", allowed=allowed),
                   "banned phrase")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "Brands like yours see 3x more orders.", allowed=allowed),
                   "claim")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject + " \N{EN DASH} hi", ok_body, allowed=allowed), "dash")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, ok_body + " You have 99 posts.", allowed=allowed), "99")
    assert found, p
    found, p = has(oc.copy_problems(ok_subject, "Hi {{first_name}},", allowed=allowed), "placeholder")
    assert found, p
    found, p = has(oc.copy_problems("", "", allowed=allowed), "empty")
    assert found, p


def test_company_name_typed_as_the_contact_is_greeted_as_there():
    from outreach import copy as c
    assert c.first_name({"company": "Loop", "contact_name": "Loop"}) == "there"
    assert c.first_name({"company": "Loop", "contact_name": "Asha Rao"}) == "Asha"


def test_stat_that_only_repeats_the_observations_number_is_left_out_of_day_1():
    from datetime import date
    from outreach import copy as c
    audit = {"audited_on": "2026-11-23", "stat_choice": "posts_30d",
             "brand_observation": "Loop posted nine times, yet the page sits at 1,348 followers.",
             "numbers": {"followers": 1348, "posts_last_30_days": 9, "last_post_date": "2026-11-20", "other": []}}
    lead = {"company": "Loop", "instagram_handle": "loop", "industry": "healthcare_aesthetics",
            "geography": "india", "contact_name": ""}
    _, body, _ = c.render_day1(lead, audit, date(2026, 11, 23))
    assert body.count("1,348") == 1 and "a gap like this" in body


def test_day1_says_the_pdf_is_attached_by_default_and_the_runner_attaches_it():
    _, body, _ = oc.render_day1(_lead(), _audit(), TODAY)
    assert oc.DAY1_ASK_WITH_PDF in body and oc.DAY1_ASK not in body
    from outreach import runner
    import inspect
    src = inspect.getsource(runner)
    assert "pdf_path=pdf_path" in src and "OUTREACH_DAY1_ATTACH_PDF" in src
