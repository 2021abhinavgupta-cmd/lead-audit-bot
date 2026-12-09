"""
Find a business's social handles by scraping its homepage for outbound
social links. Plain httpx GET (no Playwright, no semaphore) so it is cheap
and never contends with an audit's browser.
"""

import re
import threading
import time
from urllib.parse import quote_plus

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


_GOOGLE_LOCK = threading.Lock()
_GOOGLE_MIN_GAP_S = 4.0
_google_last = 0.0
_google_blocked_until = 0.0
_GOOGLE_PAUSE_S = 3600.0
_GOOGLE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

_GOOGLE_LINKS_JS = """() => {
  const out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    let href = a.getAttribute('href') || '';
    if (href.startsWith('/url?')) {
      const q = new URLSearchParams(href.split('?')[1] || '').get('q');
      if (q) href = q;
    }
    if (!/^https?:\\/\\/(www\\.)?instagram\\.com\\//i.test(href)) continue;
    const h3 = a.querySelector('h3');
    out.push({href, title: (h3 ? h3.innerText : a.innerText || '').slice(0, 200)});
  }
  return out;
}"""


def google_search_in_browser(query: str) -> list:
    """Open a real headless Chromium, search Google and return the Instagram
    links on the results page as [{href, title}]. Same engine the audits use.
    Politely spaced (one search every few seconds, one at a time). Raises on a
    block or captcha so the caller can fall back; returns [] for no results."""
    global _google_last, _google_blocked_until
    from playwright.sync_api import sync_playwright
    if time.time() < _google_blocked_until:
        raise RuntimeError("Google browser search is paused after a block")
    with _GOOGLE_LOCK:
        wait = _GOOGLE_MIN_GAP_S - (time.time() - _google_last)
        if wait > 0:
            time.sleep(wait)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    ctx = browser.new_context(user_agent=_GOOGLE_UA, locale="en-IN",
                                              viewport={"width": 1280, "height": 900})
                    page = ctx.new_page()
                    page.goto("https://www.google.com/search?hl=en&num=10&q=" + quote_plus(query),
                              wait_until="domcontentloaded", timeout=20000)
                    url = page.url
                    if "/sorry/" in url or "consent.google" in url:
                        # One try at the cookie wall, otherwise treat as blocked.
                        try:
                            page.get_by_role("button", name=re.compile("accept all|i agree", re.I)).first.click(timeout=3000)
                            page.wait_for_load_state("domcontentloaded", timeout=8000)
                        except Exception:  # noqa: BLE001
                            pass
                        if "/sorry/" in page.url or "consent.google" in page.url:
                            # Do not keep knocking: pause browser searches for an hour.
                            _google_blocked_until = time.time() + _GOOGLE_PAUSE_S
                            raise RuntimeError("Google blocked the search (captcha or consent wall)")
                    try:
                        page.wait_for_selector("a h3", timeout=6000)
                    except Exception:  # noqa: BLE001
                        pass
                    return page.evaluate(_GOOGLE_LINKS_JS) or []
                finally:
                    browser.close()
        finally:
            _google_last = time.time()


def search_instagram_handle(company: str, city: str = "", search=None, browser_search=None) -> str:
    """Fallback when a business's own site does not link its Instagram (or it has
    no site): search for '<name> <city> instagram'. Opens a real browser on
    Google first (like the audits do); if Google blocks it or finds no matching
    profile, tries DuckDuckGo. Synchronous; returns the profile URL or ''.
    Never raises. `search` / `browser_search` are injectable for tests."""
    if not (company or "").strip():
        return ""
    query = f'{company} {city} instagram'.strip()

    try:
        results = (browser_search or google_search_in_browser)(query)
        hit = pick_instagram_from_results(company, list(results or []))
        if hit:
            return hit
    except Exception as e:  # noqa: BLE001
        print(f"[Discover] Google browser search failed for {company!r}: {e}")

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
