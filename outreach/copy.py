"""
Outreach copy: the day 1 and day 4 emails, rendered from the lead and its
hand made audit. Pure and deterministic: no AI call, no database, no network.

Day 1 (owner brief section 04, decisions D1 and D2): one observation, one
fact from the recorded numbers, one revenue tie for the lead's industry and
geography, a yes/no micro ask, signed with a first name only. No agency
introduction, no call or Calendly ask, no pricing, no proof line unless
config.OUTREACH_PROOF_LINE is set (then word for word, before the ask). At
most DAY1_MAX_WORDS words (len(body.split())).

Day 4 (D2): a reply to the day 1 subject carrying 3 to 5 numbered findings
from the manual audit (high severity first), so the body stands on its own;
the line about the attached PDF is there only when the PDF is attached
(config.OUTREACH_FOLLOWUP_ATTACH_PDF).

India gets the India revenue tie; UAE and UK/Singapore get the international
tie with no Indian references; `other` has no approved copy and cannot render.

Everything rendered is plain text: nothing is HTML escaped, and every value
taken from the lead or the audit is normalised (rules.normalise) to one line,
so a stray newline can never reach a subject header. copy_problems runs the
shared copy rules (outreach/rules.py) on the rendered subject and body; the
caller passes allowed_numbers_for(...) as the allowed set.
"""
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import config
from importer.presend_gate import MERGE_TAG_RE
from outreach import leads, rules

REQUIRED_VARS = ("brand_name", "instagram_handle", "brand_observation", "instagram_stat")

DAY1_MAX_WORDS = 100
DAY4_MIN_POINTS = 3
DAY4_MAX_POINTS = 5
DAY4_VARIANT = "outreach-d4"

VARIANTS = {"india": "outreach-d1-india", "uae": "outreach-d1-intl", "uk_sg": "outreach-d1-intl"}

SUBJECT_TAIL = "one thing I noticed"
# The brief's "2-minute" wording has a dash, so the dash free version.
DAY1_ASK = "Happy to send a quick breakdown of what I found, want it?"
DAY4_OPENING = "Just following up on this, sending over the breakdown regardless so it's useful either way."
DAY4_PDF_LINE = "The full audit is attached as a PDF."
DAY4_CLOSE = "If you want to talk about fixing any of this, happy to connect."

# Revenue ties, India / international (spec section 7). No invented numbers.
REVENUE_TIES: dict[str, dict[str, str]] = {
    "d2c_ecommerce": {
        "india": "For Indian D2C brands most orders start in the DMs and on WhatsApp, so a gap like this "
                 "usually shows up as sales that never begin.",
        "intl": "For brands that sell on Instagram most orders start in the DMs, so a gap like this usually "
                "shows up as sales that never begin.",
    },
    "healthcare_aesthetics": {
        "india": "For clinics in India most new patients message before they book, so a gap like this "
                 "usually shows up as appointments that never get booked.",
        "intl": "Most new patients message a clinic before they book, so a gap like this usually shows up "
                "as appointments that never get booked.",
    },
    "real_estate": {
        "india": "Most property enquiries in India now start with a DM, so a gap like this usually shows up "
                 "as site visits that never get booked.",
        "intl": "Most property enquiries now start with a DM, so a gap like this usually shows up as "
                "viewings that never get booked.",
    },
    "restaurants_fnb": {
        "india": "For restaurants in India a lot of orders and table bookings start on Instagram, so a gap "
                 "like this usually shows up as covers you never see.",
        "intl": "A lot of orders and table bookings start on Instagram, so a gap like this usually shows up "
                "as covers you never see.",
    },
    "edtech_coaching": {
        "india": "Most admissions enquiries in India now start with a DM, so a gap like this usually shows "
                 "up as students who never enquire.",
        "intl": "Most course enquiries now start with a DM, so a gap like this usually shows up as students "
                "who never enquire.",
    },
}

# Stat thresholds (spec section 7).
LAST_POST_MIN_DAYS = 21
FEW_POSTS_MAX = 3

_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
_HONORIFICS = {"dr", "mr", "mrs", "ms", "prof"}
_LEGAL_SUFFIX_RE = re.compile(
    r"[\s,]+(?:pvt\.?\s*ltd\.?|private\s+limited|pvt\.?|ltd\.?|limited|llp|llc|l\.l\.c\.?|inc\.?"
    r"|fz\s*llc|fzco|fzc|fze|plc)$",
    re.I,
)
# The day 4 list markers ("1. " to "5. " at a line start) are not numbers the
# auditor wrote, so the number check skips them.
_LIST_MARKER_RE = re.compile(r"(?m)^[1-5]\. ")


# ---------------------------------------------------------------- values

def brand_name(lead: dict) -> str:
    """The company as one line, without a trailing legal suffix
    ("Bloom Botanics Pvt. Ltd." -> "Bloom Botanics")."""
    name = rules.normalise(str((lead or {}).get("company") or ""))
    while True:
        stripped = _LEGAL_SUFFIX_RE.sub("", name).strip(" ,")
        if not stripped or stripped == name:
            return name
        name = stripped


def _name_word(word: str) -> str | None:
    """A plain name word, capitalised when typed all lower or all upper; None
    when it holds anything but letters and apostrophes (digits, dashes, dots)."""
    if not word.replace("'", "").replace("\N{RIGHT SINGLE QUOTATION MARK}", "").isalpha():
        return None
    if word.islower() or word.isupper():
        word = word[:1].upper() + word[1:].lower()
    return word


def first_name(lead: dict) -> str:
    """The greeting name: the contact's first name, "Dr. Mehta" for an
    honorific, else "there"."""
    tokens = rules.normalise(str((lead or {}).get("contact_name") or "")).split()
    if not tokens:
        return "there"
    head = tokens[0].rstrip(".")
    if head.lower() in _HONORIFICS:
        last = _name_word(tokens[-1]) if len(tokens) > 1 else None
        return f"{_name_word(head)}. {last}" if last else "there"
    return _name_word(tokens[0]) or "there"


def _handle(lead: dict) -> str:
    return leads.normalise_handle((lead or {}).get("instagram_handle"))


def _observation(audit: dict | None) -> str:
    if not isinstance(audit, dict):
        return ""
    return rules.normalise(str(audit.get("brand_observation") or ""))


def _sentence(text: str) -> str:
    """The text ending in sentence punctuation."""
    text = text.strip()
    return text if not text or text[-1] in ".!?" else text + "."


def _numbers(audit: dict | None) -> dict:
    numbers = audit.get("numbers") if isinstance(audit, dict) else None
    return numbers if isinstance(numbers, dict) else {}


def _rounded(value) -> int | None:
    """A recorded number rounded half up (the same rounding
    rules.allowed_numbers allows), None when it is missing or not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    return int(number.to_integral_value(ROUND_HALF_UP))


def _recorded_date(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()) if value else None
    except ValueError:
        return None


def _days_since_last_post(audit: dict | None, today: date) -> int | None:
    last = _recorded_date(_numbers(audit).get("last_post_date"))
    if last is None or not isinstance(today, date):
        return None
    days = (today - last).days
    return days if days >= 0 else None


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


# ---------------------------------------------------------------- stats

def stat_options(audit: dict | None, today: date) -> list[tuple[str, str]]:
    """(key, sentence without the final full stop) for every stat the recorded
    numbers support, in order: last post 21+ days ago, 3 or fewer posts in the
    last 30 days, typical likes from the followers, the follower count. Only
    recorded numbers are used, plus the day count computed from the recorded
    last post date (never typed by anyone)."""
    numbers = _numbers(audit)
    out: list[tuple[str, str]] = []
    days = _days_since_last_post(audit, today)
    if days is not None and days >= LAST_POST_MIN_DAYS:
        out.append(("last_post", f"Your last post went up {days} days ago"))
    posts = _rounded(numbers.get("posts_last_30_days"))
    if posts is not None and 0 <= posts <= FEW_POSTS_MAX:
        if posts == 0:
            out.append(("posts_30d", "Nothing new went up in the past month"))
        else:
            out.append(("posts_30d", f"Only {_plural(posts, 'post')} went up in the past month"))
    likes = _rounded(numbers.get("median_likes"))
    followers = _rounded(numbers.get("followers"))
    if likes is not None and likes >= 1 and followers is not None and followers >= 1:
        out.append(("typical_likes", f"A typical post gets about {_plural(likes, 'like')} "
                                     f"from {_plural(followers, 'follower')}"))
    if followers is not None and followers >= 1:
        out.append(("followers", f"Your page has {_plural(followers, 'follower')}"))
    return out


def instagram_stat(audit: dict | None, today: date) -> str:
    """The auditor's chosen stat (stat_choice) when the numbers support it,
    else the first available one, else ""."""
    options = stat_options(audit, today)
    if not options:
        return ""
    choice = audit.get("stat_choice") if isinstance(audit, dict) else ""
    return dict(options).get(choice) or options[0][1]


def missing_vars(lead: dict, audit: dict | None, today: date) -> list[str]:
    """The REQUIRED_VARS that are empty for this lead and audit, in order."""
    values = {
        "brand_name": brand_name(lead),
        "instagram_handle": _handle(lead),
        "brand_observation": _observation(audit),
        "instagram_stat": instagram_stat(audit, today),
    }
    return [name for name in REQUIRED_VARS if not values[name]]


def _proof_line() -> str:
    return rules.normalise(str(getattr(config, "OUTREACH_PROOF_LINE", "") or ""))


def _sign_off() -> str:
    return rules.normalise(str(getattr(config, "OUTREACH_SIGN_OFF", "") or "")) or "Kshitij"


def allowed_numbers_for(lead: dict, audit: dict | None, today: date) -> set[str]:
    """The numbers the rendered copy may contain: the audit's recorded numbers
    and anything in the brand name or handle (rules.allowed_numbers), the day
    count derived from the recorded last post date, and the numbers in the
    owner's configured proof line (the owner's own words, D1)."""
    lead = lead or {}
    allowed = rules.allowed_numbers(_numbers(audit), brand=str(lead.get("company") or ""),
                                    handle=str(lead.get("instagram_handle") or ""))
    days = _days_since_last_post(audit, today)
    if days is not None:
        allowed.add(str(days))
    proof = _proof_line()
    if proof:
        allowed |= rules.numbers_in(proof)
        allowed |= {str(v) for w, v in rules.NUMBER_WORDS.items()
                    if re.search(rf"(?<![A-Za-z]){w}(?![A-Za-z])", proof, re.I)}
    return allowed


# ---------------------------------------------------------------- rendering

def variant_for(geography: str) -> str:
    """outreach-d1-india for India, outreach-d1-intl for UAE and UK/Singapore.
    Any other geography (including `other`) has no approved copy."""
    variant = VARIANTS.get(str(geography or "").strip().lower())
    if variant is None:
        raise ValueError(f"no approved copy for geography '{geography}' (India, UAE or UK/Singapore only)")
    return variant


def render_day1(lead: dict, audit: dict, today: date) -> tuple[str, str, str]:
    """(subject, body, variant) of the day 1 email. Raises ValueError when a
    required variable is empty, the geography has no copy or the industry is
    not on the approved list."""
    lead = lead or {}
    variant = variant_for(lead.get("geography"))
    missing = missing_vars(lead, audit, today)
    if missing:
        raise ValueError(f"missing variables: {', '.join(missing)}")
    ties = REVENUE_TIES.get(str(lead.get("industry") or ""))
    if ties is None:
        raise ValueError(f"no revenue tie for industry '{lead.get('industry')}'")
    tie = ties["india" if variant == VARIANTS["india"] else "intl"]

    brand = brand_name(lead)
    paragraphs = [
        f"Hi {first_name(lead)},",
        f"I spent some time on @{_handle(lead)} this week. {_sentence(_observation(audit))}",
        f"{_sentence(instagram_stat(audit, today))} {tie}",
    ]
    proof = _proof_line()
    if proof:
        paragraphs.append(proof)
    paragraphs += [DAY1_ASK, _sign_off()]
    return f"{brand}, {SUBJECT_TAIL}", "\n\n".join(paragraphs), variant


def _point(finding: dict) -> str:
    label = rules.normalise(str(finding.get("label") or "")).rstrip(" .:;,")
    detail = _sentence(rules.normalise(str(finding.get("detail") or "")))
    return f"{label}. {detail}" if detail else f"{label}."


def render_day4(lead: dict, audit: dict, original_subject: str, *,
                attach_pdf: bool | None = None) -> tuple[str, str]:
    """(subject, body) of the day 4 follow-up: "Re: <day 1 subject>" and 3 to
    5 numbered findings, high severity first (the audit's order within a
    severity). The PDF line is there only when the PDF is attached
    (attach_pdf, default config.OUTREACH_FOLLOWUP_ATTACH_PDF). Raises
    ValueError with fewer than 3 findings or no original subject."""
    original = rules.normalise(str(original_subject or ""))
    if not original:
        raise ValueError("the day 4 follow-up needs the day 1 subject")
    findings = [f for f in (audit or {}).get("findings") or []
                if isinstance(f, dict) and rules.normalise(str(f.get("label") or ""))]
    if len(findings) < DAY4_MIN_POINTS:
        raise ValueError(f"the day 4 breakdown needs at least {DAY4_MIN_POINTS} findings")
    ordered = sorted(findings, key=lambda f: _SEVERITY_RANK.get(f.get("severity"), len(_SEVERITY_RANK)))
    points = [f"{n}. {_point(f)}" for n, f in enumerate(ordered[:DAY4_MAX_POINTS], 1)]

    if attach_pdf is None:
        attach_pdf = bool(getattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True))
    paragraphs = [f"Hi {first_name(lead)},", DAY4_OPENING, "\n".join(points)]
    if attach_pdf:
        paragraphs.append(DAY4_PDF_LINE)
    paragraphs += [DAY4_CLOSE, _sign_off()]
    subject = original if original.lower().startswith("re:") else f"Re: {original}"
    return subject, "\n\n".join(paragraphs)


# ---------------------------------------------------------------- checks

# The engine's own fixed sentences: their only digit is the "2" in "D2C",
# which is a word, not a number anyone recorded. Every other rule still runs
# on them.
_FIXED_TEXTS = tuple(sorted({t for ties in REVENUE_TIES.values() for t in ties.values()}
                            | {DAY1_ASK, DAY4_OPENING, DAY4_PDF_LINE, DAY4_CLOSE}, key=len, reverse=True))


def _without_fixed_text(body: str) -> str:
    """The body with the engine's fixed sentences and the day 4 list markers
    blanked, for the number check only."""
    for text in _FIXED_TEXTS:
        body = body.replace(text, " ")
    return _LIST_MARKER_RE.sub("", body)


def copy_problems(subject: str, body: str, *, allowed: set[str], max_words: int | None) -> list[str]:
    """Every copy rule the rendered email breaks (empty list = it may go):
    the shared rules (dashes, hidden characters, banned phrases, result or
    benchmark claims, pricing words, emoji, numbers not in `allowed`) on the
    subject and body, an ALL CAPS or multi line subject, an unfilled
    placeholder, and more than `max_words` words in the body (None: no limit)."""
    subject = subject or ""
    body = body or ""
    allowed = set(allowed or ())
    problems: list[str] = []
    if not subject.strip():
        problems.append("subject: empty")
    if not body.strip():
        problems.append("body: empty")
    if "\n" in subject or "\r" in subject:
        problems.append("subject: more than one line")
    letters = [c for c in subject if c.isalpha()]
    if len(letters) >= 2 and all(c.isupper() for c in letters):
        problems.append("subject: written in all caps")
    problems += rules.text_problems(subject, field="subject", allowed=allowed)
    problems += rules.text_problems(body, field="body", allowed=allowed, check_numbers=False)
    problems += [f"body: {p}" for p in rules.number_problems(_without_fixed_text(body), allowed)]
    for tag in sorted(set(MERGE_TAG_RE.findall(f"{subject}\n{body}"))):
        problems.append(f"unfilled placeholder '{tag}'")
    if max_words is not None:
        words = len(body.split())
        if words > max_words:
            problems.append(f"body: {words} words, at most {max_words} words")
    return problems
