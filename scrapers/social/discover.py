"""
Find a business's social handles by scraping its homepage for outbound
social links. Plain httpx GET (no Playwright, no semaphore) so it is cheap
and never contends with an audit's browser.
"""

import re

import httpx
from bs4 import BeautifulSoup

_PLATFORM_HOSTS = {
    "instagram": "instagram.com",
    "facebook": "facebook.com",
    "linkedin": "linkedin.com",
    "youtube": "youtube.com",
}

# Substrings that mean "not the profile we want" per platform.
_REJECT = {
    "instagram": ("/p/", "/reel/", "/reels/", "/explore", "/stories/", "instagram.com/accounts"),
    "facebook": ("/sharer", "/dialog/", "/plugins/", "/tr?", "facebook.com/events"),
    "linkedin": ("/in/", "/pub/", "/sharearticle", "/sharing/"),
    "youtube": ("/watch", "/embed/", "/results", "/redirect"),
}
# LinkedIn we only want company pages.
_REQUIRE = {"linkedin": "/company/"}


def _extract_from_html(html: str) -> dict:
    out = {k: "" for k in _PLATFORM_HOSTS}
    try:
        soup = BeautifulSoup(html or "", "html.parser")
    except Exception:  # noqa: BLE001
        return out
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        low = href.lower()
        if not low.startswith("http"):
            continue
        for plat, host in _PLATFORM_HOSTS.items():
            if out[plat]:
                continue
            if host not in low:
                continue
            if any(bad in low for bad in _REJECT.get(plat, ())):
                continue
            if plat in _REQUIRE and _REQUIRE[plat] not in low:
                continue
            out[plat] = href
    return out


_NAME_STOP = {"the", "and", "pvt", "ltd", "llp", "private", "limited", "india", "official", "store", "shop"}
_IG_PROFILE = re.compile(r"^https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]{2,30})/?(?:[?#].*)?$", re.I)
_IG_NOT_PROFILE = {"p", "reel", "reels", "explore", "stories", "accounts", "tv", "direct", "about", "legal"}


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _name_matches(company: str, handle: str, title: str = "") -> bool:
    """True only when the result plainly belongs to this business: the squashed
    name and handle contain one another, or at least half of the name's real
    words (3+ letters) show up in the handle or the result title. A wrong
    business would get a cold email about someone else's account, so when in
    doubt this says no."""
    c, h = _squash(company), _squash(handle)
    if len(c) >= 4 and len(h) >= 4 and (c in h or h in c):
        return True
    words = [w for w in re.findall(r"[a-z0-9]{3,}", (company or "").lower()) if w not in _NAME_STOP]
    if not words:
        return False
    hay = h + " " + (title or "").lower()
    hits = sum(1 for w in words if w in hay)
    return hits >= max(1, (len(words) + 1) // 2) and hits >= 1 and (len(words) > 1 or words[0] in h)


def pick_instagram_from_results(company: str, results: list) -> str:
    """The first search result that is a real Instagram profile URL (not a post,
    reel or explore page) whose handle or title matches the business, else ''."""
    for r in results or []:
        url = str((r or {}).get("href") or (r or {}).get("url") or "").strip()
        m = _IG_PROFILE.match(url)
        if not m or m.group(1).lower() in _IG_NOT_PROFILE:
            continue
        if _name_matches(company, m.group(1), str((r or {}).get("title") or "")):
            return f"https://www.instagram.com/{m.group(1)}/"
    return ""


def search_instagram_handle(company: str, city: str = "", search=None) -> str:
    """Fallback when a business's own site does not link its Instagram (or it has
    no site): a web search for '<name> <city> instagram'. Synchronous; returns
    the profile URL or ''. Never raises. `search` is injectable for tests."""
    if not (company or "").strip():
        return ""
    query = f'{company} {city} instagram'.strip()
    try:
        if search is None:
            from ddgs import DDGS
            results = DDGS().text(query, max_results=10)
        else:
            results = search(query)
    except Exception as e:  # noqa: BLE001
        print(f"[Discover] instagram search failed for {company!r}: {e}")
        return ""
    return pick_instagram_from_results(company, list(results or []))


async def find_social_handles(homepage_url: str, client=None) -> dict:
    empty = {k: "" for k in _PLATFORM_HOSTS}
    if not homepage_url:
        return empty
    try:
        if client is not None:
            resp = await client.get(homepage_url)
        else:
            async with httpx.AsyncClient(timeout=5, follow_redirects=True) as c:
                resp = await c.get(homepage_url, headers={"User-Agent": "Mozilla/5.0"})
        if getattr(resp, "status_code", 200) >= 400:
            return empty
        return _extract_from_html(resp.text)
    except Exception:  # noqa: BLE001
        return empty
