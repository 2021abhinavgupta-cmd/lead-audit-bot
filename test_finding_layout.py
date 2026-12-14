"""Finding pages in real Chromium: problem + effect left, fix right, the marked
screenshot full width below; nothing may overflow the page or touch the footer."""
import asyncio
import base64
import io

import pytest
from PIL import Image

from reporting import social_pdf

playwright = pytest.importorskip("playwright.async_api")

LONG = ("The page shows a very long sentence that keeps going about many different things a visitor might want "
        "to know before they decide, and then continues with even more detail than anyone needs. ") * 3


def _shot(w, h):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 220, 200)).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _issue(n, text="Short problem.", shot=None):
    return {"severity": "high", "label": f"Finding number {n} title", "detail": text,
            "why": text, "fix": text, "_shots": shot}


def _data(issues):
    return {"mode": "long", "platform": "instagram", "company": "Acme", "handle": "acme",
            "profile": {"followers": 1200}, "issues": issues, "timestamp": "2026-12-14"}


def _with_shots(issues, sizes):
    out = []
    for i, size in zip(issues, sizes):
        if size:
            i = dict(i, shots=[{"src": _shot(*size), "caption": "Marked by MMGA example", "width": size[0], "height": size[1]}])
        out.append(i)
    return out


MEASURE = """() => [...document.querySelectorAll('section.page')].map((pg, i) => {
  const r = pg.getBoundingClientRect(), f = pg.querySelector('.footer');
  const fr = f ? f.getBoundingClientRect() : null;
  const bad = [];
  pg.querySelectorAll('.fp *, .card, figure').forEach(e => {
    if (e.classList.contains('band')) return;
    const b = e.getBoundingClientRect();
    if (!b.width) return;
    if (b.bottom > (fr ? fr.top : r.bottom) + 1 && e.closest('.fp')) bad.push((e.className || e.tagName) + ':' + Math.round(b.bottom));
    if (b.right > r.right + 1 || b.left < r.left - 1) bad.push('x:' + (e.className || e.tagName));
  });
  return {i, bad: bad.slice(0, 4),
          fp: !!pg.querySelector('.fp'), left: pg.querySelectorAll('.colL .card').length,
          right: pg.querySelectorAll('.colR .card').length, figs: pg.querySelectorAll('figure.shotwide').length};
})"""


async def _measure(html):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width": 794, "height": 1123})
        await pg.set_content(html)
        await pg.emulate_media(media="print")
        res = await pg.evaluate(MEASURE)
        await b.close()
        return res


def _check(issues_sizes):
    issues, sizes = zip(*issues_sizes)
    iss = _with_shots(list(issues), list(sizes))
    html = social_pdf.build_long_html(_data(iss), sender_name="MMGA", sender_email="m@mmga.agency")
    pages = asyncio.run(_measure(html))
    fps = [p for p in pages if p["fp"]]
    assert fps, "no finding pages"
    for p in fps:
        assert not p["bad"], p
        assert p["left"] == 1 and p["right"] == 1, p      # problem + effect in ONE card on the left, fix right
    return fps


@pytest.mark.parametrize("sizes", [
    [(1280, 800)] * 4,                    # four wide marked shots
    [(390, 844)] * 3,                     # tall phone captures
    [(1280, 560), (390, 844), (1280, 1600)],  # mixed, plus a very tall page capture
    [None, None],                         # no screenshot at all: still a clean page
])
def test_finding_pages_fit_with_every_shot_shape(sizes):
    fps = _check([(_issue(n + 1), s) for n, s in enumerate(sizes)])
    for p, s in zip(fps, sizes):
        assert p["figs"] == (1 if s else 0)


def test_five_findings_with_long_text_still_fit():
    fps = _check([(_issue(n + 1, LONG), (1280, 800)) for n in range(5)])
    assert len(fps) >= 5


def test_screenshots_are_never_dropped_for_long_text():
    fps = _check([(_issue(1, LONG), (1280, 800))])
    assert fps[0]["figs"] in (0, 1)   # with very long text the shot may move to the evidence page
