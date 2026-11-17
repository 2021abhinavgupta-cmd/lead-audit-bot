"""
Lead rules for cold outreach. Pure functions: no database, no network.

- Industry: the owner brief's approved list only (docs/outreach-brief.md
  section 03). "UAE D2C" and "UK/Singapore diaspora" are industry + geography.
- Geography: india / uae / uk_sg / other. Never mixed in one batch; `other`
  has no approved copy variant, so it is never sendable.
- Score 1 to 5: the number of the brief's five criteria met, 0 without an
  Instagram handle. Send and queue are blocked below MIN_SEND_SCORE.
- Off target leads (B2B manufacturers, agriculture, textile exporters, IT
  services) are archived, never deleted (owner rule D3).
"""
import json
import re
from types import SimpleNamespace

INDUSTRIES: dict[str, str] = {
    "d2c_ecommerce": "D2C e-commerce (fashion, lifestyle, food, beauty, supplements)",
    "healthcare_aesthetics": "Healthcare & Aesthetics",
    "real_estate": "Real estate",
    "restaurants_fnb": "Restaurants & F&B",
    "edtech_coaching": "EdTech & coaching",
}

GEOGRAPHIES: dict[str, str] = {
    "india": "India",
    "uae": "UAE",
    "uk_sg": "UK/Singapore",
    "other": "Other",
}

# Who to contact by company size (brief section 03). over_50cr is LinkedIn
# only: no cold email at all.
REVENUE_BANDS: dict[str, str] = {
    "under_5cr": "Under 5 Cr (contact the founder)",
    "5_50cr": "5 to 50 Cr (contact the marketing head)",
    "over_50cr": "Over 50 Cr (LinkedIn only, no cold email)",
    "unknown": "Unknown",
}

ARCHIVE_REASONS: dict[str, str] = {
    "b2b_manufacturer": "B2B manufacturer",
    "agriculture": "Agriculture",
    "textile_exporter": "Textile exporter",
    "it_services": "IT services",
    "no_consumer_instagram": "No consumer Instagram presence",
    "other_off_target": "Other off target",
}

STATUSES = (
    "needs_research", "ready", "queued", "sending_1", "sent_1", "sending_2", "inactive",
    "replied_manual", "bounced", "unsubscribed", "failed",
)

SOURCES = ("social", "full_audit", "import", "manual")

MIN_SEND_SCORE = 4
FOLLOWERS_MIN = 5_000
FOLLOWERS_MAX = 500_000
POSTS_REGULARLY_MIN = 4  # posts in the last 30 days

# The numbers an audit can record (Task 5 numbers_json) that scoring and copy read.
NUMBER_KEYS = (
    "followers", "following", "posts_count", "posts_last_30_days",
    "median_likes", "median_comments",
)


# ---------------------------------------------------------------- geography

_GEOGRAPHY_BY_COUNTRY = {
    **dict.fromkeys(("india", "in", "ind", "bharat", "republic of india"), "india"),
    **dict.fromkeys(("united arab emirates", "uae", "u.a.e.", "u.a.e", "emirates",
                     "dubai", "abu dhabi", "sharjah"), "uae"),
    **dict.fromkeys(("united kingdom", "uk", "u.k.", "u.k", "great britain", "britain", "gb",
                     "england", "scotland", "wales", "northern ireland",
                     "singapore", "republic of singapore", "sg"), "uk_sg"),
}


def geography_from_country(country: str) -> str:
    """Country name (as importer.csv_rules._norm_country writes it, or as typed)
    -> geography key; anything unrecognised is `other`."""
    key = re.sub(r"\s+", " ", str(country or "").strip().lower())
    return _GEOGRAPHY_BY_COUNTRY.get(key, "other")


# ---------------------------------------------------------------- handle

_HANDLE_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_URL_PREFIX = re.compile(r"^(https?://)?(www\.|m\.)?instagram\.com/", re.IGNORECASE)
# First path segments of instagram.com links that are not a profile.
_NOT_PROFILES = frozenset({"p", "reel", "reels", "tv", "explore", "stories", "accounts", "direct"})


def normalise_handle(raw: str) -> str:
    """The rules of frontend/src/fullAudit.js:parseInstagramUsername (profile URL
    or @name -> bare username, 1 to 30 of [A-Za-z0-9._]), lowercased because
    Instagram usernames are case insensitive. "" when it is not a username."""
    text = _URL_PREFIX.sub("", str(raw or "").strip())
    text = text.removeprefix("@")
    text = re.split(r"[/?#]", text)[0]
    if not _HANDLE_RE.match(text) or text.lower() in _NOT_PROFILES:
        return ""
    return text.lower()


def base_status(lead: dict) -> str:
    """`needs_research` until the lead has a usable Instagram handle, else `ready`."""
    return "ready" if normalise_handle(lead.get("instagram_handle")) else "needs_research"


# ---------------------------------------------------------------- numbers and score

def _as_int(value) -> int | None:
    """A recorded number -> int; None when it is missing or not a number.
    Accepts "15,200" and "12.5K" the way an auditor might type them."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "").lower()
    if not text:
        return None
    scale = 1
    if text[-1:] in ("k", "m"):
        scale = 1_000 if text[-1] == "k" else 1_000_000
        text = text[:-1].strip()
    try:
        return int(round(float(text) * scale))
    except ValueError:
        return None


def _auto_numbers(lead: dict) -> dict:
    """Numbers from the automatic snapshot (the Social tab's profile read).
    Unknown stays None: an unread profile has no numbers at all, and posting
    activity the reader could not see (activity_known False) is unknown, never
    zero (the fail closed rule of CLAUDE.md 5.14)."""
    snapshot = lead.get("auto_snapshot")
    if not isinstance(snapshot, dict):
        snapshot = lead.get("auto_snapshot_json")
    if not isinstance(snapshot, dict):
        return {}
    profile = snapshot.get("profile") if isinstance(snapshot.get("profile"), dict) else snapshot
    if not profile or profile.get("analyzed") is False:
        return {}
    out = {
        "followers": _as_int(profile.get("followers")),
        "following": _as_int(profile.get("following")),
        "posts_count": _as_int(profile.get("posts_count")),
    }
    if profile.get("activity_known") is not False:
        out["posts_last_30_days"] = _as_int(profile.get("posts_last_30_days"))
    engagement = snapshot.get("engagement")
    if not isinstance(engagement, dict):
        engagement = None
        try:
            from analyzer.social_audit import engagement_summary
            engagement = engagement_summary(SimpleNamespace(
                engagement_known=bool(profile.get("engagement_known")),
                recent_posts=profile.get("recent_posts") or [],
            ))
        except Exception as e:
            print(f"[Outreach] engagement summary from snapshot failed: {e}")
    if engagement:
        out["median_likes"] = _as_int(engagement.get("median_likes"))
        out["median_comments"] = _as_int(engagement.get("median_comments"))
    return out


def effective_numbers(lead: dict, audit: dict | None) -> dict:
    """The numbers scoring uses: each one the audit recorded wins (D5, the hand
    made audit), else the automatic snapshot's, else None (unknown).
    `audit` is an outreach audit dict ({"source", "numbers": {...}}) or None.
    Returns {key: int | None for NUMBER_KEYS, "sources": {key: "manual" | "auto" | None}}."""
    auto = _auto_numbers(lead)
    recorded = {}
    audit_label = "manual"
    if isinstance(audit, dict):
        raw = audit.get("numbers")
        if not isinstance(raw, dict):
            raw = audit.get("numbers_json")
        if isinstance(raw, str):  # a row read straight from the table
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = None
        recorded = raw if isinstance(raw, dict) else {}
        if audit.get("source") == "auto":
            audit_label = "auto"
    out: dict = {}
    sources: dict = {}
    for key in NUMBER_KEYS:
        value = _as_int(recorded.get(key))
        if value is not None:
            out[key], sources[key] = value, audit_label
        elif auto.get(key) is not None:
            out[key], sources[key] = auto[key], "auto"
        else:
            out[key], sources[key] = None, None
    out["sources"] = sources
    return out


def score(lead: dict, numbers: dict) -> dict:
    """Score 1 to 5 = how many of the brief's five criteria are met:
    has Instagram (a handle AND a readable profile, i.e. a known follower
    count), followers 5,000 to 500,000, posts regularly (at least 4 posts in
    the last 30 days, unknown never counts), sells D2C and brand visible (the
    operator's two checkboxes). 0 without a handle."""
    handle = normalise_handle(lead.get("instagram_handle"))
    followers = numbers.get("followers") if isinstance(numbers, dict) else None
    posts = numbers.get("posts_last_30_days") if isinstance(numbers, dict) else None

    criteria = {
        "has_instagram": bool(handle) and followers is not None,
        "followers_in_range": followers is not None and FOLLOWERS_MIN <= followers <= FOLLOWERS_MAX,
        "posts_regularly": posts is not None and posts >= POSTS_REGULARLY_MIN,
        "sells_d2c": bool(lead.get("sells_d2c")),
        "brand_visible": bool(lead.get("brand_visible")),
    }
    reasons: list[str] = []
    if not handle:
        reasons.append("No Instagram handle yet, so the lead needs research.")
    elif followers is None:
        reasons.append("Has a handle, but the profile has not been read yet.")
    else:
        reasons.append("Has a readable Instagram profile.")

    if followers is None:
        reasons.append("Follower count unknown.")
    elif criteria["followers_in_range"]:
        reasons.append(f"{followers:,} followers, inside the 5,000 to 500,000 sweet spot.")
    else:
        reasons.append(f"{followers:,} followers, outside the 5,000 to 500,000 sweet spot.")

    if posts is None:
        reasons.append("Posting activity unknown, so it does not count as regular.")
    elif criteria["posts_regularly"]:
        reasons.append(f"{posts} posts in the last 30 days, so it posts regularly.")
    else:
        reasons.append(f"Only {posts} posts in the last 30 days (needs at least {POSTS_REGULARLY_MIN}).")

    reasons.append("Sells direct to consumers." if criteria["sells_d2c"]
                   else "Not marked as selling direct to consumers.")
    reasons.append("Brand or revenue is visible." if criteria["brand_visible"]
                   else "Brand or revenue not marked as visible.")

    total = sum(criteria.values()) if handle else 0
    return {"score": total, "criteria": criteria, "reasons": reasons}


# ---------------------------------------------------------------- off target

# Ordered: the first rule that matches names the reason. Industry text is the
# CSV's industry column (Apollo style, e.g. "Information Technology & Services").
_INDUSTRY_RULES = (
    ("agriculture", re.compile(
        r"agricultur|\bagri|\bagro|\bfarming\b|\bkrishi|fertili[sz]er|pesticide|\bseeds?\b"
        r"|\branching\b|\bfisher(y|ies)\b|\btractors?\b", re.I)),
    ("textile_exporter", re.compile(
        r"textile|\byarns?\b|\bspinning\b|\bweaving\b|\bfabrics\b", re.I)),
    ("it_services", re.compile(
        r"information technology|\bit (services|solutions|consult\w*)\b|software development"
        r"|outsourcing|offshoring|\binfotech\b|\bsoftware services\b", re.I)),
    ("b2b_manufacturer", re.compile(
        r"manufactur|\bindustrial\b|machinery|\bwholesale|import and export|\bchemicals?\b"
        r"|\bplastics\b|packaging|\bmining\b|\bmetals?\b|\bsteel\b|building materials", re.I)),
)

# Organisation names are noisier than an industry column, so only words that
# almost always mean an off target business.
_ORGANISATION_RULES = (
    ("agriculture", re.compile(r"\bagro\b|\bagri\w*|\bkrishi\b|fertili[sz]er|\bseeds?\b", re.I)),
    ("textile_exporter", re.compile(r"textiles?\b|\byarns?\b|\bspinning\b|\bfabrics\b", re.I)),
    ("it_services", re.compile(r"\binfotech\b|\binfosystems?\b|\bsoftware\b|\bit (services|solutions)\b", re.I)),
    ("b2b_manufacturer", re.compile(r"manufactur|machinery|\bimpex\b|\bexports?\b|\bindustries\b", re.I)),
)

# An industry column that clearly names a consumer business: the generic
# manufacturer rule does not override it ("Food & Beverages manufacturer"
# can be a D2C brand), and the organisation name is not second guessed.
_CONSUMER = re.compile(
    r"cosmetic|beauty|skin ?care|apparel|fashion|cloth|jewel|footwear|lifestyle|e-?commerce|retail"
    r"|consumer|food|beverage|restaurant|cafe|hospitality|bakery|supplement|nutrition|wellness"
    r"|fitness|health|clinic|dental|dermatolog|aesthetic|hospital|real estate|propert|co-?living"
    r"|education|e-?learning|edtech|coaching|tutor", re.I)


def off_target_reason(industry_text: str, organization: str) -> str | None:
    """ARCHIVE_REASONS key when the industry text or organisation name looks
    like one of the brief's "do not target" groups, else None. A suggestion
    only: archiving is previewed and confirmed by the operator (Task 7)."""
    industry = str(industry_text or "").strip()
    org = str(organization or "").strip()
    consumer = bool(industry) and bool(_CONSUMER.search(industry))
    for reason, pattern in _INDUSTRY_RULES:
        if industry and pattern.search(industry):
            if reason == "b2b_manufacturer" and consumer:
                continue
            return reason
    if consumer:
        return None
    for reason, pattern in _ORGANISATION_RULES:
        if org and pattern.search(org):
            return reason
    return None
