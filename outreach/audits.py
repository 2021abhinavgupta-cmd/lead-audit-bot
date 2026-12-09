"""
Outreach audits (schema v20, owner decision D5): the hand made audit that the
day 1 email and the client PDF are built from, plus the automatic snapshot as
a first filter. One row per lead per source; an edit overwrites the manual row.

A manual audit arrives as JSON through the authenticated API (the controller
audits each lead by hand in a real browser). validate_manual_audit checks the
shape (ManualAuditIn) and the copy rules (outreach/rules.py) and returns every
problem at once; nothing is saved while any problem remains.

Screenshots are stored under SHOTS_DIR/<lead id>/ (data/outreach_shots, a
folder no static mount serves) as <sha256 prefix>.<png|jpg>, typed by their
magic bytes (never by the name the client sent), at most 5 MB and 40
megapixels each, and only when Pillow can decode them. Only the authenticated
route reads them. Files written by the first version under
data/screenshots/outreach/ are moved by migrate_legacy_screenshots (app start).
A screenshot's caption is printed under it in the client PDF, so it passes the
same copy rules as the audit text (caption_problems, at most 120 characters),
and saving a screenshot puts a queued lead back to ready like an audit edit.
"""
import hashlib
import json
import os
import re
import sqlite3
import shutil
import tempfile
import warnings
from datetime import date, datetime, timezone
from io import BytesIO
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from outreach import contact as contact_rules
from outreach import leads, rules, store
from storage import db

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS_DIR = os.path.join(BASE_DIR, "data", "outreach_shots")
# Where the first version wrote them (inside the public /screenshots folder).
LEGACY_SHOTS_DIR = os.path.join(BASE_DIR, "data", "screenshots", "outreach")
IST = ZoneInfo("Asia/Kolkata")

MAX_FINDINGS = 8
MAX_OBSERVATION_WORDS = 35
MAX_LABEL_WORDS = 10
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
MAX_SCREENSHOTS = 20
MAX_SCREENSHOT_PIXELS = 40_000_000
MAX_CAPTION_CHARS = 120  # captions are printed under the screenshot in the client PDF
MAX_NUMBER = 10 ** 9

# stat_choice -> the recorded numbers that stat sentence needs. Task 6
# (outreach.copy.stat_options) owns the sentences; this only checks the
# auditor picked one the numbers can support.
STAT_NEEDS = {
    "last_post": ("last_post_date",),
    "posts_30d": ("posts_last_30_days",),
    "typical_likes": ("median_likes", "followers"),
    "followers": ("followers",),
}

_SHOT_NAME_RE = re.compile(r"^[0-9a-f]{16}\.(?:png|jpg)$")
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"))


# ---------------------------------------------------------------- input shape

class _Strict(BaseModel):
    # A misspelled key is a 422, never silently dropped.
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class OtherNumberIn(_Strict):
    label: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=40)


class NumbersIn(_Strict):
    followers: int | None = Field(default=None, ge=0, le=MAX_NUMBER)
    following: int | None = Field(default=None, ge=0, le=MAX_NUMBER)
    posts_count: int | None = Field(default=None, ge=0, le=MAX_NUMBER)
    posts_last_30_days: int | None = Field(default=None, ge=0, le=MAX_NUMBER)
    median_likes: float | None = Field(default=None, ge=0, le=MAX_NUMBER, allow_inf_nan=False)
    median_comments: float | None = Field(default=None, ge=0, le=MAX_NUMBER, allow_inf_nan=False)
    last_post_date: date | None = None
    other: list[OtherNumberIn] = Field(default_factory=list, max_length=10)


class FindingIn(_Strict):
    severity: Literal["high", "medium", "low"]
    label: str = Field(min_length=1, max_length=120)
    detail: str = Field(min_length=1, max_length=600)
    why: str = Field(default="", max_length=600)
    fix: str = Field(default="", max_length=600)

    @field_validator("label")
    @classmethod
    def _label_words(cls, value: str) -> str:
        # The day 4 email (outreach/copy.py) keeps a label whole when it has
        # to drop details to stay under 100 words, so labels stay short.
        words = len(rules.normalise(value).split())
        if words > MAX_LABEL_WORDS:
            raise ValueError(f"{words} words, at most {MAX_LABEL_WORDS} words")
        return value


class ContactIn(_Strict):
    """The person the run found to email, from public pages only. The email is
    only ever one that is written on a page (email_source_url says which)."""
    name: str = Field(default="", max_length=120)
    role: str = Field(default="", max_length=120)
    email: str = Field(default="", max_length=254)
    email_source_url: str = Field(default="", max_length=500)
    linkedin_url: str = Field(default="", max_length=300)
    notes: str = Field(default="", max_length=300)


class CompanySizeIn(_Strict):
    """The run's estimate of the company's size from public evidence."""
    band: Literal["under_5cr", "5_50cr", "over_50cr", "unknown"] = "unknown"
    evidence: str = Field(default="", max_length=300)
    source_url: str = Field(default="", max_length=500)


class ManualAuditIn(_Strict):
    source: Literal["manual"] = "manual"
    auditor: str = Field(min_length=1, max_length=80)
    audited_on: date
    brand_observation: str = Field(min_length=1, max_length=400)
    stat_choice: Literal["", "last_post", "posts_30d", "typical_likes", "followers"] = ""
    numbers: NumbersIn = Field(default_factory=NumbersIn)
    findings: list[FindingIn] = Field(min_length=1, max_length=MAX_FINDINGS)
    contact: ContactIn | None = None
    company_size: CompanySizeIn | None = None
    # Only used when the lead has no handle yet (a website only audit found it).
    instagram_handle: str | None = Field(default=None, max_length=120)
    # Only used when the lead has no website yet (found by searching the company name).
    website: str | None = Field(default=None, max_length=300)


def _loc(loc: tuple) -> str:
    """("findings", 0, "label") -> "findings[1].label" (findings count from 1)."""
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part + 1}]"
        else:
            out += ("." if out else "") + str(part)
    return out or "audit"


def _shape_problems(err: ValidationError) -> list[str]:
    problems = []
    for e in err.errors():
        loc = tuple(e.get("loc") or ())
        if loc == ("findings",) and e.get("type") in ("too_long", "too_short"):
            got = (e.get("ctx") or {}).get("actual_length")
            problems.append(f"findings: an audit needs 1 to {MAX_FINDINGS} findings"
                            + (f" (got {got})" if got is not None else ""))
            continue
        problems.append(f"{_loc(loc)}: {e.get('msg')}")
    return problems


# ---------------------------------------------------------------- validation

def _allowed_for(numbers: dict, audited_on, lead: dict | None) -> set[str]:
    """The numbers an audit text may use: the recorded ones, the brand's and
    handle's own digits and the audit date."""
    lead = lead or {}
    allowed = rules.allowed_numbers(numbers or {}, brand=lead.get("company") or "",
                                    handle=lead.get("instagram_handle") or "")
    if audited_on:
        allowed |= rules.allowed_numbers({"audited_on": audited_on}, brand="", handle="")
    return allowed


class CaptionRulesError(ValueError):
    """A screenshot caption breaks the audit copy rules (it is printed in the PDF)."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def caption_problems(caption: str, *, audit: dict, lead: dict | None, field: str = "caption") -> list[str]:
    """Every copy rule a screenshot caption breaks, checked against the
    audit's recorded numbers like the audit text itself. Empty is fine."""
    text = str(caption or "")
    if not text.strip():
        return []
    problems = []
    clean = rules.normalise(text)
    if len(clean) > MAX_CAPTION_CHARS:
        problems.append(f"{field}: {len(clean)} characters, at most {MAX_CAPTION_CHARS}")
    allowed = _allowed_for((audit or {}).get("numbers") or {}, (audit or {}).get("audited_on"), lead)
    return problems + rules.text_problems(text, field=field, allowed=allowed)


def _plain_text_problems(text: str, field: str) -> list[str]:
    """Name, role, notes and evidence are shown to the owner and a name may be
    greeted by, so no hidden characters, lookalike letters, odd digits or emoji.
    Dashes and numbers are fine here ("Co-founder", "40 employees")."""
    problems = []
    hidden = rules.hidden_chars(text)
    if hidden:
        problems.append(f"{field}: contains hidden characters ({', '.join(hidden)}); retype the text")
    if rules.odd_digits(text):
        problems.append(f"{field}: unusual digit characters; use plain 0 to 9")
    for word in rules.mixed_script_words(text):
        problems.append(f"{field}: the word '{word}' mixes Cyrillic or Greek letters with Latin letters or digits")
    if rules.has_emoji(text):
        problems.append(f"{field}: contains an emoji")
    return problems


def _contact_clean(model: ContactIn) -> tuple[dict, list[str]]:
    """(stored contact, problems). Empty when nothing was given."""
    problems: list[str] = []
    raw = model.model_dump()
    for name in ("name", "role", "notes"):
        problems += _plain_text_problems(raw[name], f"contact.{name}")
    clean = {k: rules.normalise(v) for k, v in raw.items()}
    email = clean["email"].lower()
    clean["email"] = email
    if email:
        if not contact_rules.EMAIL_RE.match(email):
            problems.append("contact.email: not a valid email address")
        if not contact_rules.is_web_url(clean["email_source_url"]):
            problems.append("contact.email_source_url: required with an email, the public page where the "
                            "address is written (an http or https link)")
    elif clean["email_source_url"] and not contact_rules.is_web_url(clean["email_source_url"]):
        problems.append("contact.email_source_url: not an http or https link")
    if clean["linkedin_url"] and not contact_rules.is_web_url(clean["linkedin_url"], host_suffix="linkedin.com"):
        problems.append("contact.linkedin_url: not a linkedin.com link")
    if not any(clean.values()):
        return {}, problems
    clean["generic"] = bool(email and contact_rules.is_generic_email(email))
    return clean, problems


def _company_size_clean(model: CompanySizeIn) -> tuple[dict, list[str]]:
    problems = _plain_text_problems(model.evidence, "company_size.evidence")
    clean = {"band": model.band, "evidence": rules.normalise(model.evidence),
             "source_url": rules.normalise(model.source_url)}
    if clean["source_url"] and not contact_rules.is_web_url(clean["source_url"]):
        problems.append("company_size.source_url: not an http or https link")
    if model.band != "unknown" and not clean["evidence"]:
        problems.append("company_size.evidence: required with a band, say what the estimate is based on "
                        "(or use band unknown)")
    return clean, problems


def validate_manual_audit(payload: dict, *, lead: dict) -> tuple[dict | None, list[str]]:
    """(clean audit, []) when the payload is a valid manual audit for this
    lead, else (None, every problem found). Nothing here writes."""
    if not isinstance(payload, dict):
        return None, ["audit: expected a JSON object"]
    try:
        model = ManualAuditIn.model_validate(payload)
    except ValidationError as err:
        return None, _shape_problems(err)

    numbers = model.numbers.model_dump(mode="json")
    # What is checked is what is stored: hidden characters dropped, NFKC,
    # whitespace runs as one space (a hidden character is also a problem).
    clean = {
        "source": "manual",
        "auditor": rules.normalise(model.auditor),
        "audited_on": model.audited_on.isoformat(),
        "brand_observation": rules.normalise(model.brand_observation),
        "stat_choice": model.stat_choice,
        "numbers": numbers,
        "findings": [{k: (rules.normalise(v) if k != "severity" else v) for k, v in f.model_dump().items()}
                     for f in model.findings],
    }

    problems: list[str] = []
    if model.contact is not None:
        clean["contact"], more = _contact_clean(model.contact)
        problems += more
    if model.company_size is not None:
        clean["company_size"], more = _company_size_clean(model.company_size)
        problems += more
    if (model.website or "").strip():
        url = model.website.strip()
        if contact_rules.is_web_url(url):
            clean["website"] = url
        else:
            problems.append("website: not an http or https link.")
    if (model.instagram_handle or "").strip():
        found = leads.normalise_handle(model.instagram_handle)
        if found:
            clean["instagram_handle"] = found
        else:
            problems.append("instagram_handle: not a valid Instagram username or profile link.")

    allowed = _allowed_for(numbers, model.audited_on, lead)
    obs = clean["brand_observation"]
    words = len(obs.split())
    if words > MAX_OBSERVATION_WORDS:
        problems.append(f"brand_observation: {words} words, at most {MAX_OBSERVATION_WORDS} words")
    if not obs:
        problems.append("brand_observation: empty")
    problems += rules.text_problems(model.brand_observation, field="brand_observation", allowed=allowed)
    for k, (raw, f) in enumerate(zip(model.findings, clean["findings"]), 1):
        for name in ("label", "detail"):
            if not f[name]:
                problems.append(f"findings[{k}].{name}: empty")
        for name in ("label", "detail", "why", "fix"):
            problems += rules.text_problems(getattr(raw, name), field=f"findings[{k}].{name}", allowed=allowed)
    if model.audited_on > datetime.now(IST).date():
        problems.append("audited_on: in the future")

    if model.stat_choice:
        missing = [n for n in STAT_NEEDS[model.stat_choice] if numbers.get(n) is None]
        if missing:
            problems.append(f"stat_choice: '{model.stat_choice}' needs the recorded "
                            f"{' and '.join(missing)}")
    if model.numbers.last_post_date and model.numbers.last_post_date > model.audited_on:
        problems.append("numbers.last_post_date: after the audit date")
    return (clean if not problems else None), problems


# ---------------------------------------------------------------- storage

def _now() -> str:
    # Microseconds, so an edit in the same second still changes updated_at
    # (outreach/service.py compares it before setting a lead queued).
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _connect() -> sqlite3.Connection:
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _load(text, kind):
    try:
        value = json.loads(text) if text else kind()
    except (TypeError, ValueError):
        value = kind()
    return value if isinstance(value, kind) else kind()


def _decode(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    a = dict(row)
    a["findings"] = _load(a.pop("findings_json", None), list)
    a["numbers"] = _load(a.pop("numbers_json", None), dict)
    a["screenshots"] = _load(a.pop("screenshots_json", None), list)
    a["contact"] = _load(a.pop("contact_json", None), dict)
    a["company_size"] = _load(a.pop("company_size_json", None), dict)
    return a


def _row(conn, lead_id: int, source: str) -> dict | None:
    return _decode(conn.execute(
        "SELECT * FROM outreach_audits WHERE lead_id = ? AND source = ?", (lead_id, source)).fetchone())


def _upsert(conn, lead_id: int, source: str, audit: dict, *, auditor: str) -> None:
    """Insert or overwrite the (lead, source) row. Screenshots are kept: they
    are added one by one through save_screenshot."""
    now = _now()
    conn.execute(
        """INSERT INTO outreach_audits (lead_id, source, auditor, audited_on, brand_observation,
               findings_json, numbers_json, stat_choice, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(lead_id, source) DO UPDATE SET
               auditor = excluded.auditor, audited_on = excluded.audited_on,
               brand_observation = excluded.brand_observation, findings_json = excluded.findings_json,
               numbers_json = excluded.numbers_json, stat_choice = excluded.stat_choice,
               updated_at = excluded.updated_at""",
        (lead_id, source, auditor, audit.get("audited_on"), audit.get("brand_observation") or "",
         json.dumps(audit.get("findings") or []), json.dumps(audit.get("numbers") or {}),
         audit.get("stat_choice") or "", now, now),
    )
    # The contact and the company size are kept when an edit does not send them
    # (the audit editor of the app saves the audit text only); an empty object clears.
    for key, column in (("contact", "contact_json"), ("company_size", "company_size_json")):
        if key in audit:
            conn.execute(f"UPDATE outreach_audits SET {column} = ? WHERE lead_id = ? AND source = ?",
                         (json.dumps(audit[key] or {}), lead_id, source))


def _unqueue_in_tx(conn, lead_id: int) -> bool:
    """Inside the caller's transaction: a queued lead goes back to ready with
    its rendered copy and PDF cleared (compare and set on 'queued'), and the
    lead's version is bumped whatever its status. True when it was queued."""
    stamp = store.version_stamp()
    unqueued = conn.execute(
        "UPDATE outreach_leads SET status = 'ready', subject_1 = NULL, body_1 = NULL, variant_1 = NULL, "
        "pdf_path = NULL, pdf_sha256 = NULL, queued_at = NULL, batch_id = NULL, subject_2 = NULL, body_2 = NULL, "
        "updated_at = ? "
        "WHERE id = ? AND status = 'queued'", (stamp, lead_id)).rowcount > 0
    conn.execute("UPDATE outreach_leads SET updated_at = ? WHERE id = ?", (stamp, lead_id))
    return unqueued


def apply_to_lead(lead_id: int, audit: dict) -> dict:
    """What a saved audit may fill on its lead (never an address the owner typed):
    - a named, non generic contact with its source link fills contact_name,
      contact_role and email when the lead's email is empty or a placeholder
      (OUTREACH_TEST_EMAILS, example domains); it never replaces another address
      (the lead panel's "Use this contact" button does, after the owner confirms);
    - the company size band fills revenue_band while that is still `unknown`.
    Returns {"contact": bool, "revenue_band": bool, "contact_skipped": reason or None}."""
    applied = {"contact": False, "revenue_band": False, "instagram_handle": False, "website": False, "contact_skipped": None}
    lead = store.get_lead(lead_id)
    if lead is None:
        return applied
    fields: dict = {}
    contact = audit.get("contact") or {}
    if contact_rules.usable(contact):
        email = contact["email"].strip().lower()
        current = (lead.get("email") or "").strip().lower()
        if current == email:
            if not (lead.get("contact_name") or "").strip():
                fields = {"contact_name": contact["name"], "contact_role": contact.get("role") or None}
        elif current and not contact_rules.is_placeholder_email(current):
            applied["contact_skipped"] = "lead_has_email"
        else:
            from outreach import service  # lazy: service imports this module
            if db.is_suppressed(email):
                applied["contact_skipped"] = "suppressed"
            elif service._duplicate(email, None, exclude=lead_id):
                applied["contact_skipped"] = "duplicate"
            else:
                fields = {"email": email, "contact_name": contact["name"],
                          "contact_role": contact.get("role") or None}
        applied["contact"] = bool(fields)
    found = leads.normalise_handle(audit.get("instagram_handle") or "")
    if found and not leads.normalise_handle(lead.get("instagram_handle")):
        from outreach import service  # lazy: service imports this module
        if not service._duplicate(None, found, exclude=lead_id):
            fields["instagram_handle"] = found
            if lead.get("status") == "needs_research":
                fields["status"] = "ready"
            applied["instagram_handle"] = True
    site = str(audit.get("website") or "").strip()
    if site and not (lead.get("website") or "").strip():
        fields["website"] = site[:500]
        applied["website"] = True
    band = (audit.get("company_size") or {}).get("band")
    if band in leads.REVENUE_BANDS and band != "unknown" and (lead.get("revenue_band") or "unknown") == "unknown":
        fields["revenue_band"] = band
        applied["revenue_band"] = True
    if fields:
        store.update_lead(lead_id, **fields)
    return applied


def save_manual_audit(lead_id: int, clean: dict, *, auditor: str) -> dict:
    """Store a validated manual audit (overwriting the previous one), rescore
    the lead from the recorded numbers, and put a queued lead back to ready
    with its rendered copy and PDF cleared (compare and set: a lead already
    sending or sent is left alone). Returns the stored audit with "unqueued"."""
    lead = store.get_lead(lead_id)
    if lead is None:
        raise LookupError(f"No outreach lead {lead_id}")
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _upsert(conn, lead_id, "manual", clean, auditor=(auditor or clean.get("auditor") or "")[:80])
        # screenshots pointing at a finding that no longer exists lose the link
        row = _row(conn, lead_id, "manual")
        count = len(clean.get("findings") or [])
        shots = [dict(s, finding=s.get("finding") if isinstance(s.get("finding"), int)
                      and 1 <= s["finding"] <= count else None) for s in row["screenshots"]]
        if shots != row["screenshots"]:
            conn.execute("UPDATE outreach_audits SET screenshots_json = ? WHERE id = ?",
                         (json.dumps(shots), row["id"]))
        # In the same transaction as the audit: a queued lead goes back to
        # ready with its rendered copy and PDF cleared (compare and set on
        # 'queued', so a lead already sending or sent is left alone), and the
        # lead's version is bumped whatever its status, so a queue commit
        # (service._commit) that read the lead before this save fails its
        # updated_at compare and set. No moment exists where the new audit
        # sits next to the old queued copy.
        unqueued = _unqueue_in_tx(conn, lead_id)
        conn.commit()
        saved = _row(conn, lead_id, "manual")
    finally:
        conn.close()

    if unqueued and lead.get("pdf_path"):
        from outreach import service  # lazy: service imports this module
        service.remove_stale_pdf(lead_id, lead["pdf_path"])
    try:
        result = leads.score(lead, leads.effective_numbers(lead, saved))
        store.update_lead(lead_id, score=result["score"], score_json=result)
    except Exception as e:  # the audit is saved; the score is shown, not a gate here
        print(f"[Outreach] rescoring lead {lead_id} after its audit failed: {e}")
    try:
        applied = apply_to_lead(lead_id, dict(saved, instagram_handle=clean.get("instagram_handle"), website=clean.get("website")))
    except Exception as e:  # the audit is saved; the contact can be applied by hand in the panel
        print(f"[Outreach] applying the audit's contact and size to lead {lead_id} failed: {e}")
        applied = {"contact": False, "revenue_band": False, "instagram_handle": False, "contact_skipped": "error"}
    if applied.get("instagram_handle"):  # the score needs the handle
        try:
            fresh = store.get_lead(lead_id)
            result = leads.score(fresh, leads.effective_numbers(fresh, saved))
            store.update_lead(lead_id, score=result["score"], score_json=result)
        except Exception as e:
            print(f"[Outreach] rescoring lead {lead_id} after finding its handle failed: {e}")
    print(f"[Outreach] manual audit saved for lead {lead_id}"
          + (" (lead put back to ready)" if unqueued else ""))
    return dict(saved, unqueued=unqueued, applied=applied)


def _auto_from_snapshot(lead: dict, snapshot: dict) -> dict:
    """The automatic snapshot in the audit shape (source "auto")."""
    issues = snapshot.get("issues") if isinstance(snapshot, dict) else None
    findings = []
    for i in issues if isinstance(issues, list) else []:
        if isinstance(i, dict) and str(i.get("label") or "").strip():
            findings.append({"severity": i.get("severity") if i.get("severity") in ("high", "medium", "low")
                             else "low", "label": str(i.get("label")), "detail": str(i.get("detail") or ""),
                             "why": "", "fix": ""})
    numbers = leads.effective_numbers(dict(lead, auto_snapshot=snapshot), None)
    numbers.pop("sources", None)
    return {"source": "auto", "auditor": "auto", "audited_on": datetime.now(IST).date().isoformat(),
            "brand_observation": "", "stat_choice": "", "numbers": numbers,
            "findings": findings, "screenshots": []}


def save_auto_audit(lead_id: int, snapshot: dict) -> None:
    """Store the automatic snapshot as the lead's `auto` audit row."""
    lead = store.get_lead(lead_id) or {}
    audit = _auto_from_snapshot(lead, snapshot or {})
    conn = _connect()
    try:
        _upsert(conn, lead_id, "auto", audit, auditor="auto")
        conn.commit()
    finally:
        conn.close()


def get_audits(lead_id: int) -> dict:
    """{"manual": row or None, "auto": row or None, "effective": effective_audit}."""
    conn = _connect()
    try:
        manual = _row(conn, lead_id, "manual")
        auto = _row(conn, lead_id, "auto")
    finally:
        conn.close()
    return {"manual": manual, "auto": auto, "effective": _effective(lead_id, manual, auto)}


def _effective(lead_id: int, manual: dict | None, auto: dict | None) -> dict | None:
    if manual:
        return manual
    if auto:
        return auto
    lead = store.get_lead(lead_id)
    snapshot = (lead or {}).get("auto_snapshot_json")
    if isinstance(snapshot, dict) and snapshot:
        return dict(_auto_from_snapshot(lead, snapshot), lead_id=lead_id)
    return None


def manual_audit_lead_ids() -> set[int]:
    """Ids of the leads that have a saved manual audit (one query, for the list)."""
    conn = _connect()
    try:
        rows = conn.execute("SELECT lead_id FROM outreach_audits WHERE source = 'manual'").fetchall()
    finally:
        conn.close()
    return {int(r[0]) for r in rows}


def effective_audit(lead_id: int) -> dict | None:
    """The manual audit when there is one, else the stored automatic audit,
    else the lead's automatic snapshot in the same shape (source "auto")."""
    return get_audits(lead_id)["effective"]


# ---------------------------------------------------------------- screenshots

def _shot_dir(lead_id: int) -> str:
    root = os.path.realpath(SHOTS_DIR)
    folder = os.path.realpath(os.path.join(root, str(int(lead_id))))
    if os.path.dirname(folder) != root:
        raise ValueError("screenshot folder outside the outreach screenshots directory")
    return folder


def _matches_name(path: str, name: str) -> bool:
    """True when the file's sha256 starts with the 16 hex digits of its name."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()[:16] == name.split(".", 1)[0]


def migrate_legacy_screenshots() -> int:
    """Move screenshots the first version wrote under LEGACY_SHOTS_DIR/<id>/
    into SHOTS_DIR/<id>/ (the stored list holds bare file names, so nothing in
    the database changes). When the destination already exists it is kept
    only if its sha256 prefix matches its name and its size matches the
    source; otherwise the source replaces it. A file that fails is logged and
    left for the next run. Returns how many files moved. Safe to run often."""
    legacy = os.path.realpath(LEGACY_SHOTS_DIR)
    if not os.path.isdir(legacy):
        return 0
    moved = 0
    for entry in os.listdir(legacy):
        src_dir = os.path.join(legacy, entry)
        if not entry.isdigit() or not os.path.isdir(src_dir):
            continue
        try:
            dest_dir = _shot_dir(int(entry))
            os.makedirs(dest_dir, exist_ok=True)
            names = os.listdir(src_dir)
        except Exception as e:
            print(f"[Outreach] screenshot migration skipped folder {entry}: {e}")
            continue
        for name in names:
            src = os.path.join(src_dir, name)
            if not _SHOT_NAME_RE.fullmatch(name) or not os.path.isfile(src):
                continue
            dest = os.path.join(dest_dir, name)
            try:
                if os.path.exists(dest) and _matches_name(dest, name) and \
                        os.path.getsize(dest) == os.path.getsize(src):
                    os.remove(src)  # the destination already holds this exact file
                elif os.path.exists(dest):
                    os.replace(src, dest)  # a damaged copy: the original wins
                    moved += 1
                else:
                    shutil.move(src, dest)
                    moved += 1
            except Exception as e:  # one bad file never stops the rest; retried next start
                print(f"[Outreach] screenshot migration failed for {entry}/{name}: {e}")
        try:
            os.rmdir(src_dir)
        except OSError:
            pass  # something else is still in there; leave it
    try:
        os.rmdir(legacy)
    except OSError:
        pass
    if moved:
        print(f"[Outreach] moved {moved} audit screenshots out of the public screenshots folder")
    return moved


def image_type(content: bytes) -> str | None:
    """"png" or "jpg" by magic bytes, else None."""
    for magic, kind in _MAGIC:
        if content.startswith(magic):
            return kind
    return None


def _check_decodes(content: bytes, kind: str) -> None:
    """Raise ValueError unless Pillow reads the bytes as that image type, at
    most MAX_SCREENSHOT_PIXELS, and decodes it fully."""
    from PIL import Image
    expected = {"png": "PNG", "jpg": "JPEG"}[kind]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as im:
                if im.format != expected:
                    raise ValueError(f"the file is not a {expected} image")
                width, height = im.size
                if width * height > MAX_SCREENSHOT_PIXELS:
                    raise ValueError(f"the image is {width} x {height} pixels, over 40 megapixels")
                im.verify()
            with Image.open(BytesIO(content)) as im:
                im.load()
    except ValueError:
        raise
    except Exception as e:  # truncated, corrupt, a bomb, or not an image at all
        raise ValueError(f"the screenshot could not be read as a {expected} image") from e


def save_screenshot(lead_id: int, filename: str, content: bytes, *, caption: str,
                    finding: int | None) -> dict:
    """Store one screenshot for the lead's manual audit. `filename` is never
    used on disk (only its base name is kept, for display). Raises LookupError
    without a manual audit, ValueError for anything else wrong."""
    content = bytes(content or b"")
    if not content:
        raise ValueError("the screenshot is empty")
    if len(content) > MAX_SCREENSHOT_BYTES:
        raise ValueError(f"the screenshot is over 5 MB ({len(content):,} bytes)")
    kind = image_type(content)
    if kind is None:
        raise ValueError("only PNG or JPEG screenshots are accepted")
    _check_decodes(content, kind)
    raw_caption = str(caption or "")
    caption = rules.normalise(raw_caption).strip()
    original = os.path.basename(str(filename or "").replace("\\", "/"))[:120]
    name = f"{hashlib.sha256(content).hexdigest()[:16]}.{kind}"
    lead = store.get_lead(lead_id) or {}

    conn = _connect()
    unqueued = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        audit = _row(conn, lead_id, "manual")
        if audit is None:
            raise LookupError("save the manual audit before adding screenshots")
        # The caption is printed in the client PDF, so it passes the same
        # copy rules as the audit text (checked against this audit's numbers).
        problems = caption_problems(raw_caption, audit=audit, lead=lead)
        if problems:
            raise CaptionRulesError(problems)
        count = len(audit["findings"])
        if finding is not None and not (isinstance(finding, int) and 1 <= finding <= count):
            raise ValueError(f"finding must be between 1 and {count}")
        shots = [s for s in audit["screenshots"] if s.get("file") != name]
        if len(shots) >= MAX_SCREENSHOTS:
            raise ValueError(f"at most {MAX_SCREENSHOTS} screenshots per audit")
        folder = _shot_dir(lead_id)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(content)
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        entry = {"file": name, "caption": caption, "finding": finding, "type": kind,
                 "bytes": len(content), "original_name": original}
        shots.append(entry)
        conn.execute("UPDATE outreach_audits SET screenshots_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(shots), _now(), audit["id"]))
        # The client PDF shows the screenshots, so a change puts a queued lead
        # back to ready, exactly like an audit edit.
        unqueued = _unqueue_in_tx(conn, lead_id)
        conn.commit()
    finally:
        conn.close()
    if unqueued:
        print(f"[Outreach] screenshot saved for lead {lead_id} (lead put back to ready)")
        if lead.get("pdf_path"):
            from outreach import service  # lazy: service imports this module
            service.remove_stale_pdf(lead_id, lead["pdf_path"])
    return entry


def delete_screenshot(lead_id: int, name: str) -> dict:
    """Remove one screenshot from the lead's manual audit and delete its
    file. Like an upload, it changes the client PDF, so a queued lead goes
    back to ready (same transaction, `_unqueue_in_tx`). Raises LookupError
    when the lead has no manual audit or no screenshot of that name.
    Returns {"deleted": name, "unqueued": bool}."""
    name = str(name or "")
    if not _SHOT_NAME_RE.fullmatch(name):
        raise LookupError("no such screenshot")
    lead = store.get_lead(lead_id) or {}
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        audit = _row(conn, lead_id, "manual")
        if audit is None or name not in {s.get("file") for s in audit["screenshots"]}:
            raise LookupError("no such screenshot")
        shots = [s for s in audit["screenshots"] if s.get("file") != name]
        conn.execute("UPDATE outreach_audits SET screenshots_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(shots), _now(), audit["id"]))
        unqueued = _unqueue_in_tx(conn, lead_id)
        conn.commit()
    finally:
        conn.close()
    try:
        folder = _shot_dir(lead_id)
        path = os.path.realpath(os.path.join(folder, name))
        if os.path.dirname(path) == folder and os.path.isfile(path):
            os.remove(path)
    except Exception as e:  # the list no longer names it, so it is never shown or printed
        print(f"[Outreach] screenshot file for lead {lead_id} could not be removed: {e}")
    if unqueued:
        print(f"[Outreach] screenshot deleted for lead {lead_id} (lead put back to ready)")
        if lead.get("pdf_path"):
            from outreach import service  # lazy: service imports this module
            service.remove_stale_pdf(lead_id, lead["pdf_path"])
    return {"deleted": name, "unqueued": unqueued}


def screenshot_path(lead_id: int, name: str) -> str | None:
    """The file of a screenshot stored on this lead's manual audit, else None."""
    name = str(name or "")
    if not _SHOT_NAME_RE.fullmatch(name):
        return None
    conn = _connect()
    try:
        audit = _row(conn, lead_id, "manual")
    finally:
        conn.close()
    if audit is None or name not in {s.get("file") for s in audit["screenshots"]}:
        return None
    try:
        folder = _shot_dir(lead_id)
    except ValueError:
        return None
    path = os.path.realpath(os.path.join(folder, name))
    if os.path.dirname(path) != folder or not os.path.isfile(path):
        return None
    return path
