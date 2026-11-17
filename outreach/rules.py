"""
Copy rules shared by hand written audits (outreach/audits.py) and the outreach
email copy (Task 6). Pure functions: no database, no network.

The rules (plan Global Constraints, owner decision D1):
  - no dash of any kind: "-", U+2010 to U+2015, U+2212;
  - no spam or generic AI phrase (importer/presend_gate.BANNED_PHRASES), no
    "full service agency", no MMGA introduction;
  - no result or benchmark claim: "3x", "guarantee", "ROI", "industry
    average", "on average", "benchmark";
  - no pricing words ("price", "pricing", "cost you", "rs", "inr", "aed", "₹");
  - no emoji;
  - no number the auditor did not record (numbers in the brand name or the
    Instagram handle are fine). "12,400", "12.4K" and "12400" are the same
    number; Indian grouping ("1,24,000") is read too.
"""
import re
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

from importer.presend_gate import BANNED_PHRASES

DASHES = re.compile(r"[-‐-―−]")

# Outreach only, on top of the presend gate's list: no agency pitch at all.
OUTREACH_BANNED = ("full service agency", "mmga")
_BANNED_RE = re.compile(
    r"(?<![\w])(?:" + "|".join(re.escape(p) for p in (*BANNED_PHRASES, *OUTREACH_BANNED)) + r")(?![\w])",
    re.I,
)

# Result and benchmark claims (D1). "3x", "2.5 x", "3×" but not "1080x1080".
_CLAIM_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:x(?![A-Za-z0-9])|×)"
    r"|\bguarantee\w*|\broi\b|\bindustry averages?\b|\bon average\b|\bbenchmark\w*",
    re.I,
)

_PRICING_RE = re.compile(r"\bprices?\b|\bpricing\b|\bcost you\b|\brs\b\.?|\binr\b|\baed\b|₹", re.I)

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0001FC00-\U0001FFFF"
    "️‍⃣]"
)

# A written number: digits with optional comma groups (Western or Indian), an
# optional decimal part and an optional K/M suffix glued to it ("12.4K").
_NUMBER_RE = re.compile(r"(?<![\d.,])(\d+(?:,\d+)*)(\.\d+)?([kKmM](?![A-Za-z]))?")
_SCALE = {"k": 1_000, "m": 1_000_000}


def has_dash(text: str) -> bool:
    return bool(DASHES.search(text or ""))


def banned_hits(text: str) -> list[str]:
    """Banned phrases found (lowercased, sorted, unique)."""
    return sorted({m.group(0).lower() for m in _BANNED_RE.finditer(text or "")})


def claim_hits(text: str) -> list[str]:
    """Result or benchmark claims found, as written (sorted, unique)."""
    return sorted({m.group(0).strip() for m in _CLAIM_RE.finditer(text or "")})


def pricing_hits(text: str) -> list[str]:
    return sorted({m.group(0).lower() for m in _PRICING_RE.finditer(text or "")})


def has_emoji(text: str) -> bool:
    return bool(_EMOJI_RE.search(text or ""))


def _canonical(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def numbers_in(text: str) -> set[str]:
    """Every number written in the text, normalised: commas removed, K and M
    multiplied out, a whole number without decimals ("12.4K" -> "12400",
    "1,24,000" -> "124000", "4.50" -> "4.5")."""
    out: set[str] = set()
    for whole, frac, suffix in _NUMBER_RE.findall(text or ""):
        try:
            value = Decimal(whole.replace(",", "") + (frac or ""))
        except InvalidOperation:
            continue
        if suffix:
            value *= _SCALE[suffix.lower()]
        out.add(_canonical(value))
    return out


def _forms(value) -> set[str]:
    """The ways a recorded number may be written: exactly, and for 1,000 and
    up rounded or cut to thousands with one decimal ("12.4K", "12K")."""
    if value is None or isinstance(value, bool):
        return set()
    if isinstance(value, date):
        return {str(value.year), str(value.month), str(value.day)}
    if isinstance(value, str):
        text = value.strip()
        try:
            return _forms(date.fromisoformat(text))
        except ValueError:
            return numbers_in(text)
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
                    forms.add(_canonical((number / step).to_integral_value(mode) * step))
    return forms


def allowed_numbers(numbers: dict, *, brand: str, handle: str) -> set[str]:
    """Every number hand written text may contain: the recorded numbers (and
    the parts of a recorded date), the `other` values, and any number in the
    brand name or the Instagram handle."""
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
        allowed |= {str(int(d)) for d in re.findall(r"\d+", text)}
    return allowed


def text_problems(text: str, *, field: str, allowed: set[str], check_numbers: bool = True) -> list[str]:
    """Every copy rule this text breaks, each message naming the field."""
    text = text or ""
    problems: list[str] = []
    dashes = sorted(set(DASHES.findall(text)))
    if dashes:
        shown = ", ".join(f"U+{ord(d):04X}" if d != "-" else "'-'" for d in dashes)
        problems.append(f"{field}: contains a dash ({shown}); rewrite it without dashes")
    for hit in banned_hits(text):
        problems.append(f"{field}: banned phrase '{hit}'")
    for hit in claim_hits(text):
        problems.append(f"{field}: result or benchmark claim '{hit}' (not allowed, owner rule D1)")
    for hit in pricing_hits(text):
        problems.append(f"{field}: pricing word '{hit}'")
    if has_emoji(text):
        problems.append(f"{field}: contains an emoji")
    if check_numbers:
        for number in sorted(numbers_in(text) - set(allowed), key=lambda s: (len(s), s)):
            problems.append(f"{field}: the number {number} was not recorded; "
                            "add it to the recorded numbers or remove it")
    return problems
