"""
Outreach copy: the day 1 and day 4 emails, rendered from the lead and its
hand made audit. Pure and deterministic: no AI call, no database, no network.

Word counting (both emails): len(body.split()) on the rendered body,
greeting and sign off included, subject excluded. Owner brief section 04:
at most 100 words per email.

Day 1 (owner brief section 04, decisions D1 and D2): one observation, one
fact from the recorded numbers, one claim free revenue tie for the lead's
industry and geography, a yes/no micro ask, signed with a first name only. No
agency introduction, no call or Calendly ask, no pricing, no proof line
unless config.OUTREACH_PROOF_LINE is set (then word for word, before the ask).
render_day1 refuses to render more than DAY1_MAX_WORDS words.

Day 4 (D2): a reply to the day 1 subject carrying 3 to 5 numbered findings
from the manual audit (high severity first), so the body stands on its own;
the line about the attached PDF is there only when the PDF is attached
(config.OUTREACH_FOLLOWUP_ATTACH_PDF). To stay within DAY4_MAX_WORDS it drops
whole points from the bottom down to 3 (keeping their details), then whole
details (never part of a sentence) from the bottom point up, and refuses to
render if 3 bare labels are still too long.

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

MAX_WORDS = 100
DAY1_MAX_WORDS = MAX_WORDS
DAY4_MAX_WORDS = MAX_WORDS
DAY4_MIN_POINTS = 3
DAY4_MAX_POINTS = 5
DAY4_VARIANT = "outreach-d4"

VARIANTS = {"india": "outreach-d1-india", "uae": "outreach-d1-intl", "uk_sg": "outreach-d1-intl"}

SUBJECT_TAIL = "one thing I noticed"
DAY1_OPENING = "I had a proper look at @{handle} recently."
# The brief's "2-minute" wording has a dash, so the dash free version.
DAY1_ASK = "Happy to send a quick breakdown of what I found, want it?"
# Used instead when the audit PDF is attached to the day 1 email (OUTREACH_DAY1_ATTACH_PDF).
DAY1_ASK_WITH_PDF = "I put what I found in the attached PDF, happy to talk it through if useful."
DAY4_OPENING = "Just following up on this, sending over the breakdown regardless so it's useful either way."
DAY4_PDF_LINE = "The full audit is attached as a PDF."
DAY4_CLOSE = "If you want to talk about fixing any of this, happy to connect."

# Revenue ties, India / international. Claim free: no "most", no numbers,
# only what a gap like this can mean.
REVENUE_TIES: dict[str, dict[str, str]] = {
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

# Used only for a lead the owner ticked "send anyway" whose industry has no tie above.
GENERAL_TIE = {
    "india": "For a brand in India, a gap like this can mean customers who would have found you through "
             "Instagram never get in touch.",
    "intl": "For a brand, a gap like this can mean customers who would have found you through Instagram "
            "never get in touch.",
}

# Stat thresholds (spec section 7).
LAST_POST_MIN_DAYS = 21
FEW_POSTS_MAX = 3

_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
                "October", "November", "December")
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}
_HONORIFICS = {"dr", "mr", "mrs", "ms", "prof"}
# A role mailbox name is not a person: greet "there".
_NOT_A_NAME = {
    "info", "team", "marketing", "admin", "hello", "sales", "support", "contact", "office",
    "customer", "care", "reception", "enquiries", "enquiry", "accounts", "bookings", "booking", "hr",
    "careers", "billing", "orders", "help", "desk", "frontdesk",
}
_LEGAL_SUFFIX = (r"(?:pvt\.?\s*ltd\.?|private\s+limited|private\s+ltd\.?|ltd\.?\s*co\.?|pvt\.?|ltd\.?|limited|llp"
                 r"|l\.l\.c\.?|llc\.?|inc\.?|fz[\s\-]?llc\.?|fz[\s\-]?co|fzc|fze|dmcc|plc)")
_LEGAL_SUFFIX_RE = re.compile(rf"[\s,]+{_LEGAL_SUFFIX}$", re.I)
# A company written as nothing but legal words ("Pvt Ltd") is kept as written.
_ONLY_LEGAL_RE = re.compile(rf"(?:(?:{_LEGAL_SUFFIX}|private)[\s,]*)+", re.I)
_TRAILING_CO_RE = re.compile(r"[\s,&]+co\.?$", re.I)
_BRAND_STOPWORDS = {"the", "a", "an", "and", "of", "&"}
# The day 4 list markers ("1. " to "5. " at a line start).
_LIST_MARKER_RE = re.compile(r"(?m)^[1-5]\. ")


# ---------------------------------------------------------------- values

def brand_name(lead: dict) -> str:
    """The company as one line, without a trailing legal suffix
    ("Bloom Botanics Pvt. Ltd." -> "Bloom Botanics", "Bloom FZ-LLC" ->
    "Bloom", "Bloom Co. Ltd" -> "Bloom"). The company is kept as written when
    stripping would leave nothing or a lone stopword ("The Limited")."""
    original = rules.normalise(str((lead or {}).get("company") or ""))
    name = original
    while True:
        stripped = _LEGAL_SUFFIX_RE.sub("", name).strip(" ,")
        if stripped == name:
            break
        name = stripped
    if name != original:
        name = _TRAILING_CO_RE.sub("", name).strip(" ,&")
    if not name or name.lower() in _BRAND_STOPWORDS or _ONLY_LEGAL_RE.fullmatch(name):
        return original
    return name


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
    honorific, else "there" (no name, an odd one, or a role like "Info")."""
    tokens = rules.normalise(str((lead or {}).get("contact_name") or "")).split()
    if not tokens or tokens[0].lower().strip(".,") in _NOT_A_NAME:
        return "there"
    # The company name typed as the contact ("Loop") is not a person.
    if " ".join(tokens).lower() == brand_name(lead or {}).lower():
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


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def _written_date(when: date, today: date) -> str:
    """"5 September", with the year when it is not today's year."""
    text = f"{when.day} {_MONTH_NAMES[when.month - 1]}"
    return text if when.year == today.year else f"{text} {when.year}"


# ---------------------------------------------------------------- stats

def stat_options(audit: dict | None, today: date) -> list[tuple[str, str]]:
    """(key, sentence without the final full stop) for every stat the recorded
    numbers support, in order: the last post date when it is 21+ days before
    today (written as the recorded date, never as a count of days), 3 or fewer
    posts in the 30 days before the audit, typical likes from the followers,
    the follower count. Only recorded numbers and the recorded date appear."""
    numbers = _numbers(audit)
    out: list[tuple[str, str]] = []
    last = _recorded_date(numbers.get("last_post_date"))
    if last is not None and isinstance(today, date) and (today - last).days >= LAST_POST_MIN_DAYS:
        out.append(("last_post", f"Your last post went up on {_written_date(last, today)}"))
    posts = _rounded(numbers.get("posts_last_30_days"))
    if posts is not None and 0 <= posts <= FEW_POSTS_MAX:
        if posts == 0:
            out.append(("posts_30d", "Nothing new went up in the month before I looked"))
        else:
            out.append(("posts_30d", f"Only {_plural(posts, 'post')} went up in the month before I looked"))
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
    and dates (including the audit date) and anything in the brand name or
    handle (rules.allowed_numbers). The proof line's numbers are not here:
    copy_problems leaves the proof line out of the number check instead, so
    they are allowed only inside it. `today` is unused (kept for the callers)."""
    lead = lead or {}
    allowed = rules.allowed_numbers(_numbers(audit), brand=str(lead.get("company") or ""),
                                    handle=str(lead.get("instagram_handle") or ""))
    audited_on = _recorded_date((audit or {}).get("audited_on") if isinstance(audit, dict) else None)
    if audited_on is not None:
        allowed |= rules.allowed_numbers({"audited_on": audited_on}, brand="", handle="")
    return allowed


# ---------------------------------------------------------------- rendering

def _words(text: str) -> int:
    return len(text.split())


def variant_for(geography: str) -> str:
    """outreach-d1-india for India, outreach-d1-intl for UAE and UK/Singapore.
    Any other geography (including `other`) has no approved copy."""
    variant = VARIANTS.get(str(geography or "").strip().lower())
    if variant is None:
        raise ValueError(f"no approved copy for geography '{geography}' (India, UAE or UK/Singapore only)")
    return variant


def _repeats(stat: str, observation: str) -> bool:
    """True when every number in the stat sentence already appears in the observation."""
    nums = re.findall(r"\d[\d,]*", stat or "")
    return bool(nums) and all(n in (observation or "") for n in nums)


def render_day1(lead: dict, audit: dict, today: date) -> tuple[str, str, str]:
    """(subject, body, variant) of the day 1 email. Raises ValueError when a
    required variable is empty, the geography has no copy, the industry is
    not on the approved list, or the body is over DAY1_MAX_WORDS words
    (body words including greeting and sign off, subject excluded; a long
    proof line or observation can do this)."""
    lead = lead or {}
    variant = variant_for(lead.get("geography"))
    missing = missing_vars(lead, audit, today)
    if missing:
        raise ValueError(f"missing variables: {', '.join(missing)}")
    ties = REVENUE_TIES.get(str(lead.get("industry") or ""))
    if ties is None and lead.get("allow_override"):
        ties = GENERAL_TIE  # owner chose "send anyway" for a lead outside the approved industries
    if ties is None:
        raise ValueError(f"no revenue tie for industry '{lead.get('industry')}'")
    tie = ties["india" if variant == VARIANTS["india"] else "intl"]

    stat = instagram_stat(audit, today)
    if _repeats(stat, _observation(audit)):
        stat = ""  # the observation already says this number: say it once
    paragraphs = [
        f"Hi {first_name(lead)},",
        f"{DAY1_OPENING.format(handle=_handle(lead))} {_sentence(_observation(audit))}",
        f"{_sentence(stat)} {tie}".strip(),
    ]
    proof = _proof_line()
    if proof:
        paragraphs.append(proof)
    ask = DAY1_ASK_WITH_PDF if getattr(config, "OUTREACH_DAY1_ATTACH_PDF", True) else DAY1_ASK
    paragraphs += [ask, _sign_off()]
    body = "\n\n".join(paragraphs)
    words = _words(body)
    if words > DAY1_MAX_WORDS:
        raise ValueError(f"the day 1 email is {words} words, at most {DAY1_MAX_WORDS}; "
                         "shorten the observation or the proof line")
    return f"{brand_name(lead)}, {SUBJECT_TAIL}", body, variant


def _label_sentence(label: str) -> str:
    """A day 4 label as a sentence: a full stop added unless it already ends
    in sentence punctuation ("Where do people buy?" never becomes "?.")."""
    return label if label[-1:] in ".?!" else label + "."


def render_day4(lead: dict, audit: dict, original_subject: str, *,
                attach_pdf: bool | None = None) -> tuple[str, str]:
    """(subject, body) of the day 4 follow-up: "Re: <day 1 subject>" and 3 to
    5 numbered findings ("N. Label. Detail."), high severity first (the
    audit's order within a severity). The PDF line is there only when the PDF
    is attached (attach_pdf, default config.OUTREACH_FOLLOWUP_ATTACH_PDF).

    At most DAY4_MAX_WORDS body words (greeting and sign off included,
    subject excluded): while over, points are dropped from the bottom while
    more than 3 remain (each kept point keeps its detail); then the detail of
    the lowest point that still has one is dropped ("N. Label."), working up.
    Nothing is cut mid sentence. Raises ValueError with fewer than 3 findings, no
    original subject, or when 3 bare labels are still over the limit."""
    original = rules.normalise(str(original_subject or ""))
    if not original:
        raise ValueError("the day 4 follow-up needs the day 1 subject")
    findings = [f for f in (audit or {}).get("findings") or []
                if isinstance(f, dict) and rules.normalise(str(f.get("label") or ""))]
    if len(findings) < DAY4_MIN_POINTS:
        raise ValueError(f"the day 4 breakdown needs at least {DAY4_MIN_POINTS} findings")
    ordered = sorted(findings, key=lambda f: _SEVERITY_RANK.get(f.get("severity"), len(_SEVERITY_RANK)))
    points = [[rules.normalise(str(f.get("label") or "")).rstrip(" .:;,"),
               _sentence(rules.normalise(str(f.get("detail") or "")))]
              for f in ordered[:DAY4_MAX_POINTS]]

    if attach_pdf is None:
        attach_pdf = bool(getattr(config, "OUTREACH_FOLLOWUP_ATTACH_PDF", True))
    greeting = f"Hi {first_name(lead)},"

    def build() -> str:
        lines = [f"{n}. {_label_sentence(label)} {detail}" if detail else f"{n}. {_label_sentence(label)}"
                 for n, (label, detail) in enumerate(points, 1)]
        paragraphs = [greeting, DAY4_OPENING, "\n".join(lines)]
        if attach_pdf:
            paragraphs.append(DAY4_PDF_LINE)
        paragraphs += [DAY4_CLOSE, _sign_off()]
        return "\n\n".join(paragraphs)

    body = build()
    while _words(body) > DAY4_MAX_WORDS:
        with_detail = [i for i, (_, detail) in enumerate(points) if detail]
        if len(points) > DAY4_MIN_POINTS:
            points.pop()
        elif with_detail:
            points[with_detail[-1]][1] = ""
        else:
            raise ValueError(f"the day 4 breakdown is {_words(body)} words, at most {DAY4_MAX_WORDS}; "
                             "shorten the finding labels")
        body = build()
    subject = original if original.lower().startswith("re:") else f"Re: {original}"
    return subject, body


def day4_body_for(body: str, attach_pdf: bool) -> str:
    """The stored day 4 body (rendered with the PDF line at queue time) as it
    goes out: the PDF line paragraph is removed when the PDF is not attached.
    Removing a whole paragraph never adds words or breaks a sentence."""
    body = body or ""
    if attach_pdf:
        return body
    paragraphs = body.split("\n\n")
    return "\n\n".join(p for p in paragraphs if p.strip() != DAY4_PDF_LINE)


# ---------------------------------------------------------------- checks

def copy_problems(subject: str, body: str, *, allowed: set[str], max_words: int | None = MAX_WORDS,
                  numbered_points: bool = False) -> list[str]:
    """Every copy rule the rendered email breaks (empty list = it may go):
    the shared rules (dashes, hidden characters, banned phrases, result or
    benchmark claims, pricing words, emoji, numbers not in `allowed`) on the
    subject and body, an ALL CAPS or multi line subject, an unfilled
    placeholder, and more than `max_words` body words (len(body.split()),
    greeting and sign off included, subject excluded; default 100 for both
    emails, None for no limit).

    The configured proof line (config.OUTREACH_PROOF_LINE, owner supplied, D1)
    is exempt from the claim check and its numbers are allowed only inside
    it: it is blanked out of the body before the claim and number checks of
    the rest, and checked on its own for everything else.
    numbered_points=True (day 4 only) skips the "1. " to "5. " list markers
    in the number check."""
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

    proof = _proof_line()
    rest = body
    if proof and proof in body:
        rest = body.replace(proof, " ")
        problems += rules.text_problems(proof, field="proof line", allowed=set(), check_numbers=False,
                                        check_claims=False)
    problems += rules.text_problems(rest, field="body", allowed=allowed, check_numbers=False)
    number_text = _LIST_MARKER_RE.sub("", rest) if numbered_points else rest
    problems += [f"body: {p}" for p in rules.number_problems(number_text, allowed)]

    for tag in sorted(set(MERGE_TAG_RE.findall(f"{subject}\n{body}"))):
        problems.append(f"unfilled placeholder '{tag}'")
    if max_words is not None:
        words = _words(body)
        if words > max_words:
            problems.append(f"body: {words} words, at most {max_words} words")
    return problems
