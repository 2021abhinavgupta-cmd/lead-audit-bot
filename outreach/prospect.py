"""
Find leads: one button from "niche + city" to scored leads in the Outreach tab.

    Google Maps search -> Instagram link on the business's own site ->
    a light read of the public Instagram profile -> the deterministic social
    audit (no AI) -> the brief's 1 to 5 score -> the email published on the
    site or in the bio -> an outreach lead with its automatic audit.

It never sends, queues or writes copy. Every lead it adds still needs the
owner's hand audit (brand_observation, D5) and a queue click before anything
can go out, and every gate of the Outreach tab still applies.

Quality rules:
  * Off target businesses (B2B, agriculture, textile, IT, docs/outreach-brief.md
    section 03) are skipped before any Instagram read.
  * A lead is added only when it scores at least `min_score` (default 4, the
    send threshold) on the brief's five criteria. "Sells D2C" is the operator's
    statement for the whole run (the form's checkbox); "brand visible" is never
    assumed, so an automatic lead tops out at 4 and the operator can tick it.
  * The email is only one the business itself publishes (its site's contact
    pages or its Instagram bio). No guessed address is ever stored.
  * Instagram is read politely through the shared throttle (20 s apart, 20
    profiles an hour, a 60 minute pause if Instagram pushes back). When the
    limit is reached the job waits and carries on instead of failing, and says
    so in its status. Post previews are skipped (one page load per profile).
  * One job at a time, in process memory. A restart loses the progress view,
    never a lead already added (each one is written as soon as it qualifies).
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timedelta, timezone

from outreach import leads, service, suggest

IST = timezone(timedelta(hours=5, minutes=30))

MAX_TARGET = 30          # the brief's weekly volume
MAX_CANDIDATES = 60      # businesses pulled from Maps per run
DEFAULT_TARGET = 10
IG_WAIT_LIMIT_S = 65 * 60  # longest single wait for Instagram's read limit
_RESULTS_KEPT = 200

# Niche words -> the brief's industries (outreach/leads.INDUSTRIES), for the
# form's "pick for me" default. Checked in order.
_INDUSTRY_HINTS = (
    ("healthcare_aesthetics", r"clinic|derma|skin ?care clinic|dental|dentist|aesthetic|hair transplant|"
                              r"physio|wellness|spa\b|ayurved|hospital|cosmetic surgeon|laser"),
    ("real_estate", r"real estate|realty|propert|builder|developer|co-?living|apartment|villa"),
    ("restaurants_fnb", r"restaurant|cafe|café|bakery|bistro|bar\b|brewery|cloud kitchen|"
                        r"dessert|food truck|qsr|pizzeria|patisserie"),
    ("edtech_coaching", r"coach|tutor|academy|institute|classes|course|edtech|training|school of"),
    ("d2c_ecommerce", r"brand|fashion|apparel|clothing|boutique|jewel|beauty|cosmetic|skincare|"
                      r"supplement|nutrition|footwear|lifestyle|home decor|candle|perfume|fragrance|"
                      r"tea|coffee|snack|organic|store|shop"),
)

_EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


_NAME_SPLIT = re.compile(r"\s+[-–—|:]\s+|\s*\|\s*")


def clean_company_name(raw: str) -> str:
    """The brand name out of a Google listing title. Listings are often
    keyword stuffed ("The Skin Story - Best Indian Brand for Skin Care
    Products", "Glow | Organic Skincare Mumbai"); the name becomes the email
    subject, where the dash would also break the copy rules. Keeps the first
    part when it is a real name (2+ letters)."""
    name = re.sub(r"\s+", " ", str(raw or "")).strip()
    parts = [p.strip() for p in _NAME_SPLIT.split(name) if p and p.strip()]
    if len(parts) > 1 and len(re.sub(r"[^A-Za-z]", "", parts[0])) >= 2:
        name = parts[0]
    return name[:200]


def guess_industry(niche: str) -> str:
    text = (niche or "").lower()
    for key, pattern in _INDUSTRY_HINTS:
        if re.search(pattern, text):
            return key
    return "d2c_ecommerce"


# ---------------------------------------------------------------- dependencies

@dataclass
class Deps:
    """Everything that touches the network, injectable for tests."""
    search: object            # async (niche, city, limit) -> list[dict] (Maps rows)
    find_handles: object      # async (website) -> {"instagram": url, ...}
    read_instagram: object    # sync (handle) -> SocialProfile
    ig_wait_seconds: object   # sync () -> float, 0 when a read may go now
    check_link: object        # sync (url) -> dict | None
    find_email: object        # sync (website) -> str
    sleep: object = asyncio.sleep
    # sync (company, city) -> instagram url | "". Web search fallback when the
    # site has no Instagram link (or the listing has no site). None = off.
    search_handle: object = None


def default_deps() -> Deps:
    from analyzer.social_link import check_bio_link
    from enrichment.decision_maker import DecisionMaker
    from scrapers.google_maps import GoogleMapsScraper
    from scrapers.social import instagram_web
    from scrapers.social.discover import find_social_handles, search_instagram_handle

    maps = GoogleMapsScraper()
    finder = DecisionMaker()

    def read(handle: str):
        # embed_fetch=None: profile page only, one load per business.
        return instagram_web.read_instagram(handle, embed_fetch=None)

    def email(website: str) -> str:
        try:
            return finder._scrape_website_for_email(website) or ""
        except Exception as e:  # noqa: BLE001
            print(f"[FindLeads] email lookup failed for {website}: {e}")
            return ""

    return Deps(
        search=lambda niche, city, limit: maps.scrape_google_maps(niche, city, limit=limit),
        find_handles=find_social_handles,
        read_instagram=read,
        ig_wait_seconds=instagram_web._THROTTLE.seconds_until_free,
        check_link=check_bio_link,
        find_email=email,
        search_handle=search_instagram_handle,
    )


# ---------------------------------------------------------------- job state

@dataclass
class Job:
    id: str
    params: dict
    state: str = "running"           # running | done | cancelled | failed
    stage: str = "Starting"
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    candidates: int = 0
    checked: int = 0
    added: int = 0
    waiting_until: float | None = None
    error: str = ""
    results: list = field(default_factory=list)
    cancel: bool = False

    def view(self) -> dict:
        skipped: dict[str, int] = {}
        for r in self.results:
            if r["outcome"] != "added":
                skipped[r["reason_code"]] = skipped.get(r["reason_code"], 0) + 1
        return {
            "id": self.id, "params": self.params, "state": self.state, "stage": self.stage,
            "running": self.state == "running",
            "started_at": self.started_at, "finished_at": self.finished_at,
            "candidates": self.candidates, "checked": self.checked, "added": self.added,
            "target": self.params.get("target"),
            "waiting_until": self.waiting_until, "error": self.error,
            "skipped_by_reason": skipped,
            "results": list(self.results),
        }


_current: Job | None = None
_task: asyncio.Task | None = None


def status() -> dict:
    return {"job": _current.view() if _current else None}


def is_running() -> bool:
    return bool(_current and _current.state == "running")


def cancel() -> bool:
    if not is_running():
        return False
    _current.cancel = True
    _current.stage = "Stopping after the current business"
    return True


class Busy(Exception):
    pass


def clean_params(raw: dict) -> tuple[dict, list[str]]:
    """Validate the form. Returns (params, problems)."""
    raw = raw if isinstance(raw, dict) else {}
    problems: list[str] = []
    niche = str(raw.get("niche") or "").strip()[:120]
    city = str(raw.get("city") or "").strip()[:120]
    if not niche:
        problems.append("Type what kind of business to look for (for example: skincare brand).")
    if not city:
        problems.append("Type a city or area (for example: Mumbai).")
    industry = str(raw.get("industry") or "").strip() or guess_industry(niche)
    if industry not in leads.INDUSTRIES:
        problems.append("Pick one of the listed industries.")
    geography = str(raw.get("geography") or "india").strip()
    if geography not in leads.GEOGRAPHIES or geography == "other":
        problems.append("Pick India, UAE or UK/Singapore.")
    try:
        target = int(raw.get("target") or DEFAULT_TARGET)
    except (TypeError, ValueError):
        target = DEFAULT_TARGET
    target = max(1, min(MAX_TARGET, target))
    try:
        min_score = int(raw.get("min_score") or leads.MIN_SEND_SCORE)
    except (TypeError, ValueError):
        min_score = leads.MIN_SEND_SCORE
    # The owner's override: add small / low score accounts too and tick "send
    # anyway" on each (outreach/service._check ignores score, industry list and
    # company size for a lead with allow_override). Needs a readable profile
    # still, so the floor is 1.
    override = raw.get("override") is True
    min_score = 1 if override else max(3, min(5, min_score))
    params = {
        "niche": niche, "city": city, "industry": industry, "geography": geography,
        "target": target, "min_score": min_score, "override": override,
        "sells_d2c": raw.get("sells_d2c", True) is not False,
        "candidates": max(target, min(MAX_CANDIDATES, target * 4)),
    }
    return params, problems


def start(params: dict, deps: Deps | None = None) -> dict:
    """Start a job in the running event loop. Raises Busy when one runs."""
    global _current, _task
    if is_running():
        raise Busy("A Find leads run is already going. Stop it or wait for it to finish.")
    job = Job(id=uuid.uuid4().hex[:12], params=params)
    _current = job
    _task = asyncio.get_running_loop().create_task(run(job, deps or default_deps()))
    return job.view()


# ---------------------------------------------------------------- the run

def _as_dict(obj) -> dict:
    return asdict(obj) if is_dataclass(obj) else dict(obj or {})


def _record(job: Job, row: dict, outcome: str, code: str, reason: str, **extra) -> None:
    job.results.append({
        "company": row.get("company", ""), "website": row.get("website", ""),
        "handle": row.get("handle", ""), "outcome": outcome, "reason_code": code,
        "reason": reason, **extra,
    })
    if len(job.results) > _RESULTS_KEPT:
        del job.results[0]


def _bio_email(profile) -> str:
    match = _EMAIL_IN_TEXT.search(getattr(profile, "bio", "") or "")
    return match.group(0).lower() if match else ""


def _first_missing(score: dict) -> str:
    """The most useful 'why not' line out of leads.score's reasons."""
    crit = score.get("criteria", {})
    reasons = score.get("reasons", [])
    if not crit.get("followers_in_range") and len(reasons) > 1:
        return reasons[1]
    if not crit.get("posts_regularly") and len(reasons) > 2:
        return reasons[2]
    return "Scored below the bar the brief sets for sending."


async def _wait_for_instagram(job: Job, deps: Deps) -> bool:
    """Wait (politely) until an Instagram read may go. False if cancelled or
    the wait is longer than IG_WAIT_LIMIT_S."""
    wait = float(deps.ig_wait_seconds() or 0)
    if wait <= 0:
        return True
    if wait > IG_WAIT_LIMIT_S:
        return False
    job.waiting_until = time.time() + wait
    resume = datetime.fromtimestamp(job.waiting_until, IST).strftime("%H:%M")
    job.stage = (f"Waiting for Instagram's hourly read limit (to stay polite), "
                 f"carrying on at about {resume} India time")
    while wait > 0 and not job.cancel:
        step = min(wait, 5.0)
        await deps.sleep(step)
        wait = float(deps.ig_wait_seconds() or 0)
    job.waiting_until = None
    return not job.cancel


async def run(job: Job, deps: Deps) -> None:
    p = job.params
    try:
        job.stage = f"Searching Google Maps for {p['niche']} in {p['city']}"
        rows = await deps.search(p["niche"], p["city"], p["candidates"])
        job.candidates = len(rows or [])
        if not rows:
            job.state, job.stage = "done", "Google Maps found no businesses for that search. Try a wider area or another wording."
            return
        for i, maps_row in enumerate(rows):
            if job.cancel:
                job.state = "cancelled"
                break
            if job.added >= p["target"]:
                break
            job.checked = i + 1
            await _one(job, deps, maps_row, i + 1)
        if job.cancel and job.state == "running":
            job.state = "cancelled"
        if job.state == "running":
            job.state = "done"
        found = f"Added {job.added} lead{'s' if job.added != 1 else ''} to Outreach"
        if job.state == "cancelled":
            job.stage = f"Stopped. {found}."
        elif job.added < p["target"]:
            job.stage = (f"{found}, fewer than the {p['target']} asked for: the rest did not pass the checks. "
                         "Try another niche or city to find more.")
        else:
            job.stage = f"Done. {found}."
    except Exception as e:  # noqa: BLE001  (the job must end with a clear message)
        print(f"[FindLeads] run {job.id} failed: {e!r}")
        job.state = "failed"
        job.error = str(e) or e.__class__.__name__
        job.stage = f"Stopped by an error: {job.error}"
    finally:
        job.finished_at = time.time()
        job.waiting_until = None


async def _one(job: Job, deps: Deps, maps_row: dict, n: int) -> None:
    p = job.params
    listing_name = str(maps_row.get("Company") or "").strip()
    company = clean_company_name(listing_name)
    website = str(maps_row.get("Website") or "").strip()
    category = str(maps_row.get("Category") or "")
    row = {"company": company, "website": website, "handle": ""}
    prefix = f"{n} of {job.candidates}: {company or 'business'}"

    if not company:
        _record(job, row, "skipped", "no_name", "The listing has no business name.")
        return
    off = leads.off_target_reason(category, listing_name)
    if off:
        _record(job, row, "skipped", "off_target",
                f"Looks like {leads.ARCHIVE_REASONS.get(off, 'an off target business').lower()}, "
                "which the brief says not to contact.")
        return
    job.stage = f"{prefix}: looking for its Instagram"
    handles = {}
    if website:
        try:
            handles = await deps.find_handles(website) or {}
        except Exception as e:  # noqa: BLE001
            print(f"[FindLeads] handle lookup failed for {website}: {e}")
            handles = {}
    handle = leads.normalise_handle(handles.get("instagram") or "")
    found_by_search = False
    if not handle and deps.search_handle:
        # Not on its own site: search the web for "<name> <city> instagram".
        job.stage = f"{prefix}: searching Google for its Instagram"
        try:
            url = await asyncio.to_thread(deps.search_handle, company, p["city"])
        except Exception as e:  # noqa: BLE001
            print(f"[FindLeads] instagram search failed for {company}: {e}")
            url = ""
        handle = leads.normalise_handle(url or "")
        found_by_search = bool(handle)
    row["handle"] = handle
    if not handle:
        if not website:
            _record(job, row, "skipped", "no_website",
                    "No website on the Google listing, and a search found no Instagram account for it.")
        else:
            _record(job, row, "skipped", "no_instagram",
                    "Its website does not link to an Instagram account, and a search found none.")
        return
    existing = await asyncio.to_thread(service._duplicate, None, handle)
    if existing:
        _record(job, row, "skipped", "duplicate", f"Already in Outreach (lead {existing['id']}).",
                lead_id=existing["id"])
        return

    if not await _wait_for_instagram(job, deps):
        if job.cancel:
            return
        _record(job, row, "skipped", "instagram_paused",
                "Instagram reads are paused for longer than an hour. Run again later.")
        job.cancel = True  # nothing else can be read either
        return

    job.stage = f"{prefix}: reading @{handle} on Instagram"
    profile = None
    for attempt in (1, 2):
        try:
            profile = await asyncio.to_thread(deps.read_instagram, handle)
            break
        except Exception as e:  # noqa: BLE001  (a browser hiccup: one retry)
            print(f"[FindLeads] Instagram read of @{handle} failed (try {attempt}): {e!r}")
            if attempt == 1:
                await deps.sleep(5)
    if profile is None:
        _record(job, row, "failed", "instagram_error", "The Instagram page could not be opened (tried twice).")
        return
    if not getattr(profile, "analyzed", True):
        _record(job, row, "skipped", "instagram_unreadable",
                getattr(profile, "note", "") or "The Instagram profile could not be read.")
        return

    numbers = {
        "followers": profile.followers,
        "posts_last_30_days": profile.posts_last_30_days if getattr(profile, "activity_known", True) else None,
    }
    draft_lead = {"instagram_handle": handle, "sells_d2c": p["sells_d2c"], "brand_visible": False}
    score = leads.score(draft_lead, numbers)
    row.update(followers=profile.followers, score=score["score"])
    if score["score"] < p["min_score"]:
        _record(job, row, "skipped", "low_score",
                f"Score {score['score']} of 5. {_first_missing(score)}",
                followers=profile.followers, score=score["score"])
        return

    # The full deterministic audit (no AI), exactly what the Social tab stores.
    from analyzer.audience_quality import audience_quality, outreach_issue
    from analyzer.social_audit import audit_profile, engagement_summary, lead_score

    link_check = None
    if getattr(profile, "link_url", ""):
        job.stage = f"{prefix}: checking the link in its bio"
        try:
            link_check = await asyncio.to_thread(deps.check_link, profile.link_url)
        except Exception as e:  # noqa: BLE001  (never call a link broken on our own failure)
            print(f"[FindLeads] bio link check failed: {e}")
    issues = audit_profile(profile, website=website, link_check=link_check)
    audience = audience_quality(profile)
    reach = outreach_issue(audience)
    if reach and not any(i.label == "Low engagement" for i in issues):
        issues.append(reach)
    issue_dicts = [_as_dict(i) for i in issues]

    job.stage = f"{prefix}: looking for a published email"
    email = _bio_email(profile)
    if not email and website:
        email = (await asyncio.to_thread(deps.find_email, website) or "").strip().lower()
    if email and not service._EMAIL_RE.match(email):
        email = ""

    snapshot = {
        "platform": "instagram",
        "profile": _as_dict(profile),
        "issues": issue_dicts,
        "lead_score": lead_score(profile, issues, audience=audience),
        "audience_quality": audience,
        "engagement": engagement_summary(profile),
        "note": getattr(profile, "note", "") or "",
    }
    payload = {
        "company": company[:200], "website": website[:500], "instagram_handle": handle,
        "industry": p["industry"], "geography": p["geography"], "sells_d2c": p["sells_d2c"],
        "source": "find_leads", "source_ref": f"find-leads {job.id}", "auto_snapshot": snapshot,
    }
    if email:
        payload["email"] = email
    if p.get("override"):
        payload["allow_override"] = True
    try:
        lead = await asyncio.to_thread(service.create_from_payload, payload)
    except service.FlowError as e:
        detail = e.detail if isinstance(e.detail, dict) else {"message": str(e.detail)}
        code = detail.get("code") or "rejected"
        _record(job, row, "skipped", "duplicate" if code == "duplicate" else "rejected",
                detail.get("message") or "Outreach did not accept this lead.", lead_id=detail.get("lead_id"))
        return
    job.added += 1
    hint = suggest.suggest_observation(issue_dicts)
    _record(job, row, "added", "added",
            ("Added. " if email else "Added, but no published email was found: add one in Review. ")
            + ("Instagram found by web search, check it is the right account. " if found_by_search else "")
            + ("Added with override (send anyway). " if p.get("override") and score["score"] < leads.MIN_SEND_SCORE else "")
            + (f"Top issue: {issue_dicts[0]['label']}." if issue_dicts else "No issues found on the profile."),
            lead_id=lead["id"], score=lead.get("score"), followers=profile.followers, email=email,
            suggestion=hint["text"])
