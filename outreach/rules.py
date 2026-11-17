"""
Copy rules shared by hand written audits (outreach/audits.py) and the outreach
email copy (Task 6). Pure functions: no database, no network.

The rules (plan Global Constraints, owner decision D1):
  - no dash of any kind: every Unicode dash punctuation character (category
    Pd: "-", U+2010 to U+2015, ...), U+2212 minus and U+00AD soft hyphen;
  - no hidden characters (Unicode category Cf: zero width spaces and joiners,
    word joiner, soft hyphen, bidi controls), no unusual digit characters
    (superscript, circled, fullwidth, fractions), no word that mixes Cyrillic
    or Greek letters with Latin letters or digits;
  - no spam or generic AI phrase (importer/presend_gate.BANNED_PHRASES), no
    "full service agency", no MMGA introduction;
  - no result or benchmark claim: "3x", "guarantee", "ROI", "industry
    average", "on average", "benchmark";
  - no pricing words ("price", "pricing", "cost you", "rs", "inr", "aed", the
    rupee sign);
  - no emoji or pictographs;
  - no number the auditor did not record, written in digits or in words
    ("three", "twice", "lakh", "half", "double", "threefold"). Numbers in
    the brand name or the Instagram handle are fine.

Every check runs on the normalised text (normalise(): hidden characters
removed, NFKC, runs of whitespace as one space) and the phrase checks also on
its Latin skeleton (Cyrillic and Greek look alikes mapped to Latin), so
"3\N{NO-BREAK SPACE}x", "３x", "guar\N{ZERO WIDTH SPACE}antee" and a Cyrillic
"x" cannot slip through.

The allowed set from allowed_numbers holds three kinds of strings:
  "12400"            the exact number, written in any form (12400, 12,400,
                     1,24,000 style, 12.4K when that is exact);
  "k:12000"          an abbreviated form only ("12K" for 12,400): the same
                     value written out ("12,000") is still refused;
  "date:2026-03-05"  a recorded date, allowed only written as a date
                     (5/3/2026, 2026/03/05, 5 March, March 5th, 5 Mar 2026).
                     Its day and month never unlock bare numbers; its year does.
"""
import re
import sys
import unicodedata
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

from importer.presend_gate import BANNED_PHRASES

_MINUS = "\N{MINUS SIGN}"
_SOFT_HYPHEN = "\N{SOFT HYPHEN}"


def _dash_class() -> str:
    chars = [chr(c) for c in range(sys.maxunicode + 1) if unicodedata.category(chr(c)) == "Pd"]
    chars += [_MINUS, _SOFT_HYPHEN]
    return "[" + "".join(re.escape(c) for c in sorted(set(chars))) + "]"


DASHES = re.compile(_dash_class())

# Outreach only, on top of the presend gate's list: no agency pitch at all.
OUTREACH_BANNED = ("full service agency", "mmga")
_BANNED_RE = re.compile(
    r"(?<![\w])(?:" + "|".join(re.escape(p) for p in (*BANNED_PHRASES, *OUTREACH_BANNED)) + r")(?![\w])",
    re.I,
)

# Result and benchmark claims (D1). "3x", "2.5 x", "3 times" is not a claim on
# its own (the number check covers it); "1080x1080" is not a claim.
_CLAIM_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:x(?![A-Za-z0-9])|\N{MULTIPLICATION SIGN})"
    r"|\bguarantee\w*|\broi\b|\bindustry averages?\b|\bon average\b|\bbenchmark\w*",
    re.I,
)

_PRICING_RE = re.compile(r"\bprices?\b|\bpricing\b|\bcost you\b|\brs\b\.?|\binr\b|\baed\b|\N{INDIAN RUPEE SIGN}",
                         re.I)

# Emoji and other pictographs (Extended_Pictographic style ranges).
_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF\U0001FC00-\U0001FFFF"
    "\U00002600-\U000027BF\U00002B00-\U00002BFF"
    "\U00002190-\U000021FF\U00002300-\U000023FF\U000025A0-\U000025FF"
    "\U00002934-\U00002935\U0000203C\U00002049\U00003030\U0000303D"
    "\U00003297\U00003299\U000024C2\U00002122\U00002139"
    "\U0000FE0F\U0000200D\U000020E3"
    "]"
)

# A written number: digits with optional comma groups (Western or Indian), an
# optional decimal part and an optional K/M suffix glued to it ("12.4K").
_NUMBER_RE = re.compile(r"(\d+(?:,\d+)*)(\.\d+)?([kKmM](?![A-Za-z]))?")
_SCALE = {"k": 1_000, "m": 1_000_000}

# Quantities written as words. "one" is left out ("one thing I noticed").
NUMBER_WORDS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "hundred": 100, "hundreds": 100, "thousand": 1_000, "thousands": 1_000,
    "lakh": 100_000, "lakhs": 100_000, "crore": 10_000_000, "crores": 10_000_000,
    "million": 1_000_000, "millions": 1_000_000, "billion": 1_000_000_000, "billions": 1_000_000_000,
    "zero": 0, "half": 0.5, "couple": 2, "double": 2, "triple": 3,
    "twice": 2, "thrice": 3, "dozen": 12, "dozens": 12,
}
# "<number word>fold" ("threefold", "tenfold") counts as that number.
_FOLD = "fold"


def _number_word(word: str):
    """The value of a number word (or "<number word>fold"), else None."""
    word = word.lower()
    value = NUMBER_WORDS.get(word)
    if value is None and word.endswith(_FOLD):
        value = NUMBER_WORDS.get(word[:-len(_FOLD)])
    return value
_WORD_RE = re.compile(r"[A-Za-z]+")

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9, "october": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")(?![A-Za-z])\.?"
_ORD = r"(?:st|nd|rd|th)?"
_DATE_NUMERIC_RE = re.compile(r"(?<!\d)(\d{1,4})[/.\-](\d{1,2})[/.\-](\d{1,4})(?!\d)")
_DATE_DAY_MONTH_RE = re.compile(rf"(?<!\d)(\d{{1,2}}){_ORD}\s+(?:of\s+)?{_MONTH}(?:,?\s+(\d{{4}}))?(?!\d)", re.I)
_DATE_MONTH_DAY_RE = re.compile(rf"\b{_MONTH}\s+(\d{{1,2}}){_ORD}(?:,?\s+(\d{{4}}))?(?!\d)", re.I)

# Cyrillic and Greek letters that look like Latin ones.
_CONFUSABLE_PAIRS = (
    "\N{CYRILLIC SMALL LETTER A}a", "\N{CYRILLIC SMALL LETTER VE}b", "\N{CYRILLIC SMALL LETTER IE}e",
    "\N{CYRILLIC SMALL LETTER KA}k", "\N{CYRILLIC SMALL LETTER EM}m", "\N{CYRILLIC SMALL LETTER EN}h",
    "\N{CYRILLIC SMALL LETTER O}o", "\N{CYRILLIC SMALL LETTER ER}p", "\N{CYRILLIC SMALL LETTER ES}c",
    "\N{CYRILLIC SMALL LETTER TE}t", "\N{CYRILLIC SMALL LETTER U}y", "\N{CYRILLIC SMALL LETTER HA}x",
    "\N{CYRILLIC SMALL LETTER BYELORUSSIAN-UKRAINIAN I}i", "\N{CYRILLIC SMALL LETTER JE}j",
    "\N{CYRILLIC SMALL LETTER DZE}s", "\N{CYRILLIC SMALL LETTER KOMI DE}d",
    "\N{CYRILLIC CAPITAL LETTER A}A", "\N{CYRILLIC CAPITAL LETTER VE}B", "\N{CYRILLIC CAPITAL LETTER IE}E",
    "\N{CYRILLIC CAPITAL LETTER KA}K", "\N{CYRILLIC CAPITAL LETTER EM}M", "\N{CYRILLIC CAPITAL LETTER EN}H",
    "\N{CYRILLIC CAPITAL LETTER O}O", "\N{CYRILLIC CAPITAL LETTER ER}P", "\N{CYRILLIC CAPITAL LETTER ES}C",
    "\N{CYRILLIC CAPITAL LETTER TE}T", "\N{CYRILLIC CAPITAL LETTER U}Y", "\N{CYRILLIC CAPITAL LETTER HA}X",
    "\N{CYRILLIC CAPITAL LETTER BYELORUSSIAN-UKRAINIAN I}I", "\N{CYRILLIC CAPITAL LETTER JE}J",
    "\N{CYRILLIC CAPITAL LETTER DZE}S",
    "\N{GREEK SMALL LETTER ALPHA}a", "\N{GREEK SMALL LETTER OMICRON}o", "\N{GREEK SMALL LETTER NU}v",
    "\N{GREEK SMALL LETTER RHO}p", "\N{GREEK SMALL LETTER TAU}t", "\N{GREEK SMALL LETTER UPSILON}u",
    "\N{GREEK SMALL LETTER CHI}x", "\N{GREEK SMALL LETTER IOTA}i", "\N{GREEK SMALL LETTER KAPPA}k",
    "\N{GREEK CAPITAL LETTER ALPHA}A", "\N{GREEK CAPITAL LETTER BETA}B", "\N{GREEK CAPITAL LETTER EPSILON}E",
    "\N{GREEK CAPITAL LETTER ZETA}Z", "\N{GREEK CAPITAL LETTER ETA}H", "\N{GREEK CAPITAL LETTER IOTA}I",
    "\N{GREEK CAPITAL LETTER KAPPA}K", "\N{GREEK CAPITAL LETTER MU}M", "\N{GREEK CAPITAL LETTER NU}N",
    "\N{GREEK CAPITAL LETTER OMICRON}O", "\N{GREEK CAPITAL LETTER RHO}P", "\N{GREEK CAPITAL LETTER TAU}T",
    "\N{GREEK CAPITAL LETTER UPSILON}Y", "\N{GREEK CAPITAL LETTER CHI}X",
)
_SKELETON = str.maketrans({pair[0]: pair[1] for pair in _CONFUSABLE_PAIRS})


# Unicode Default_Ignorable_Code_Point (DerivedCoreProperties.txt; Python's
# unicodedata does not expose it) plus characters that render as a blank but
# are letters or symbols: U+2800 braille blank, the Hangul fillers (U+3164,
# U+115F, U+1160, U+FFA0, already in the property) and U+034F.
_IGNORABLE_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x2800, 0x2800),
    (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)
_IGNORABLE = frozenset(c for lo, hi in _IGNORABLE_RANGES for c in range(lo, hi + 1))


def _is_hidden(c: str) -> bool:
    return ord(c) in _IGNORABLE or unicodedata.category(c) == "Cf"


def _strip_hidden(text: str) -> str:
    return "".join(c for c in text if not _is_hidden(c))


# ---------------------------------------------------------------- normalising

def hidden_chars(text: str) -> list[str]:
    """Hidden characters in the text (format characters, category Cf; Default
    Ignorable code points such as variation selectors and the Hangul fillers;
    the braille blank), as U+XXXX codes."""
    return sorted({f"U+{ord(c):04X}" for c in text or "" if _is_hidden(c)})


def odd_digits(text: str) -> list[str]:
    """Digit like characters that are not 0 to 9 (superscript, circled,
    fullwidth, other scripts' digits, fractions)."""
    return sorted({c for c in text or ""
                   if c not in "0123456789" and (c.isdigit() or unicodedata.numeric(c, None) is not None)})


def normalise(text: str) -> str:
    """Hidden characters (hidden_chars) removed, NFKC, every run of whitespace (including no
    break spaces and newlines) as one space, trimmed."""
    # Stripped before and after NFKC: NFKC maps U+FFA0 and U+3164 to U+1160.
    text = _strip_hidden(unicodedata.normalize("NFKC", _strip_hidden(text or "")))
    return re.sub(r"\s+", " ", text).strip()


def skeleton(text: str) -> str:
    """Normalised text with Cyrillic and Greek look alikes mapped to Latin."""
    return normalise(text).translate(_SKELETON)


def _script(c: str) -> str:
    try:
        name = unicodedata.name(c)
    except ValueError:
        return ""
    return name.split(" ", 1)[0]


def mixed_script_words(text: str) -> list[str]:
    """Words that mix Cyrillic or Greek letters with Latin letters or digits."""
    out = []
    for word in re.findall(r"\w+", normalise(text)):
        scripts = {_script(c) for c in word if c.isalpha()}
        foreign = scripts & {"CYRILLIC", "GREEK"}
        if foreign and ("LATIN" in scripts or any(c in "0123456789" for c in word)):
            out.append(word)
    return sorted(set(out))


# ---------------------------------------------------------------- simple checks

def has_dash(text: str) -> bool:
    return bool(DASHES.search(text or "")) or bool(DASHES.search(normalise(text)))


def banned_hits(text: str) -> list[str]:
    """Banned phrases found (lowercased, sorted, unique)."""
    return sorted({m.group(0).lower() for m in _BANNED_RE.finditer(skeleton(text))})


def claim_hits(text: str) -> list[str]:
    """Result or benchmark claims found, as written (sorted, unique)."""
    return sorted({m.group(0).strip() for m in _CLAIM_RE.finditer(skeleton(text))})


def pricing_hits(text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in _PRICING_RE.finditer(skeleton(text))})


def has_emoji(text: str) -> bool:
    """An emoji or pictograph in the text as written or once normalised
    (a halfwidth arrow becomes an arrow)."""
    return bool(_EMOJI_RE.search(text or "")) or bool(_EMOJI_RE.search(normalise(text)))


# ---------------------------------------------------------------- numbers

def _canonical(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def _written(text: str) -> list[tuple[str, bool]]:
    """(canonical value, written with a K/M suffix) for every number in the text."""
    out = []
    for whole, frac, suffix in _NUMBER_RE.findall(text or ""):
        try:
            value = Decimal(whole.replace(",", "") + (frac or ""))
        except InvalidOperation:
            continue
        if suffix:
            value *= _SCALE[suffix.lower()]
        out.append((_canonical(value), bool(suffix)))
    return out


def numbers_in(text: str) -> set[str]:
    """Every number written in the text, normalised: commas removed, K and M
    multiplied out, a whole number without decimals ("12.4K" -> "12400",
    "1,24,000" -> "124000", "4.50" -> "4.5")."""
    return {value for value, _ in _written(normalise(text))}


def _as_date(value) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _forms(value) -> set[str]:
    """The allowed strings for one recorded value (see the module docstring)."""
    if value is None or isinstance(value, bool):
        return set()
    when = _as_date(value)
    if when is not None:
        return {str(when.year), f"date:{when.isoformat()}"}
    if isinstance(value, str):
        return {v for v, _ in _written(normalise(value))}
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return set()
    if not number.is_finite():
        return set()
    forms = {_canonical(number)}
    if number != number.to_integral_value():
        forms.add(_canonical(number.to_integral_value(ROUND_HALF_UP)))
    for unit in (Decimal(1_000), Decimal(1_000_000)):
        if abs(number) >= unit:
            for step in (unit, unit / 10):
                for mode in (ROUND_HALF_UP, ROUND_DOWN):
                    forms.add("k:" + _canonical((number / step).to_integral_value(mode) * step))
    return forms


def allowed_numbers(numbers: dict, *, brand: str, handle: str) -> set[str]:
    """Every number hand written text may contain: the recorded numbers (and
    recorded dates, see the module docstring), the `other` values, and any
    number in the brand name or the Instagram handle."""
    allowed: set[str] = set()
    for key, value in (numbers or {}).items():
        if key == "other":
            for item in value or []:
                if isinstance(item, dict):
                    allowed |= _forms(str(item.get("value") or ""))
            continue
        allowed |= _forms(value)
    for text in (brand or "", handle or ""):
        allowed |= numbers_in(text)
        allowed |= {str(int(d)) for d in re.findall(r"\d+", normalise(text))}
    return allowed


def _year(text: str | None) -> int | None:
    if not text:
        return None
    y = int(text)
    return y + 2000 if y < 100 else y


def _blank_recorded_dates(text: str, allowed: set[str]) -> str:
    """Replace each date written as a date that is a recorded date with spaces."""
    recorded = {s[5:] for s in allowed if s.startswith("date:")}
    if not recorded:
        return text
    days = {(int(d[5:7]), int(d[8:10])) for d in recorded}

    def known(y, m, d) -> bool:
        if y is None:
            return (m, d) in days
        try:
            return date(y, m, d).isoformat() in recorded
        except ValueError:
            return False

    def numeric(m):
        a, b, c = m.group(1), m.group(2), m.group(3)
        if len(a) == 4:  # y/m/d
            ok = known(int(a), int(b), int(c))
        else:  # d/m/y (the Indian and UK order)
            ok = known(_year(c), int(b), int(a))
        return " " * len(m.group(0)) if ok else m.group(0)

    def day_month(m):
        ok = known(_year(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        return " " * len(m.group(0)) if ok else m.group(0)

    def month_day(m):
        ok = known(_year(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
        return " " * len(m.group(0)) if ok else m.group(0)

    text = _DATE_NUMERIC_RE.sub(numeric, text)
    text = _DATE_DAY_MONTH_RE.sub(day_month, text)
    return _DATE_MONTH_DAY_RE.sub(month_day, text)


def number_problems(text: str, allowed: set[str]) -> list[str]:
    """The numbers (digits or words) in the text that were not recorded."""
    plain = _blank_recorded_dates(skeleton(text), allowed)
    bad: set[str] = set()
    for value, suffixed in _written(plain):
        if value in allowed or (suffixed and f"k:{value}" in allowed):
            continue
        bad.add(value)
    words = set()
    for word in _WORD_RE.findall(plain):
        value = _number_word(word)
        if value is not None and str(value) not in allowed:
            words.add((word.lower(), value))
    out = [f"the number {n} was not recorded; add it to the recorded numbers or remove it"
           for n in sorted(bad, key=lambda s: (len(s), s))]
    out += [f"the number word '{w}' ({v}) was not recorded; add it to the recorded numbers or remove it"
            for w, v in sorted(words)]
    return out


# ---------------------------------------------------------------- all rules

def text_problems(text: str, *, field: str, allowed: set[str], check_numbers: bool = True,
                  check_claims: bool = True) -> list[str]:
    """Every copy rule this text breaks, each message naming the field.
    check_claims=False is only for the owner's configured proof line (D1:
    a real result supplied by the owner, used word for word)."""
    text = text or ""
    problems: list[str] = []
    hidden = hidden_chars(text)
    if hidden:
        problems.append(f"{field}: contains hidden characters ({', '.join(hidden)}); retype the text")
    dashes = sorted(set(DASHES.findall(text)) | set(DASHES.findall(normalise(text))))
    if dashes:
        shown = ", ".join("'-'" if d == "-" else f"U+{ord(d):04X}" for d in dashes)
        problems.append(f"{field}: contains a dash ({shown}); rewrite it without dashes")
    odd = odd_digits(text)
    if odd:
        problems.append(f"{field}: unusual digit characters ({', '.join(f'U+{ord(c):04X}' for c in odd)}); "
                        "use plain 0 to 9")
    for word in mixed_script_words(text):
        problems.append(f"{field}: the word '{word}' mixes Cyrillic or Greek letters with Latin letters "
                        "or digits")
    for hit in banned_hits(text):
        problems.append(f"{field}: banned phrase '{hit}'")
    for hit in (claim_hits(text) if check_claims else []):
        problems.append(f"{field}: result or benchmark claim '{hit}' (not allowed, owner rule D1)")
    for hit in pricing_hits(text):
        problems.append(f"{field}: pricing word '{hit}'")
    if has_emoji(text):
        problems.append(f"{field}: contains an emoji")
    if check_numbers:
        problems += [f"{field}: {p}" for p in number_problems(text, set(allowed))]
    return problems
