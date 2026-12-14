"""
The MMGA audit PDF look, shared by the website design review (reporting/report.py)
and the long Instagram audit (reporting/social_pdf.py), so the two halves of the
combined PDF cannot drift apart.

Look: the owner's MMGA deck ("Hey! this is MMGA!", 2026-11-26): orange gradient
cover with the white MMGA logo, off white pages, royal blue / navy / lime
accents, Staatliches (embedded) for display headings, Helvetica/Arial for text.

Layout rules (owner asked for a designer's pass, 2026-11-26; from report design
guidance: summary first, three or more text levels made by size/weight/colour,
spacing on a 6 pt rhythm, body text 13 pt or more because the PDF is mostly
opened from an email on a phone, few boxes, whitespace on purpose):
- A4 210 x 297 mm printed with margin 0; 18 mm side and top margins, footer band.
- Spacing steps (6 pt = 2.12 mm): 4.2, 6.35, 8.5, 12.7, 16.9 mm.
- Type scale (1.25 from 13 pt): 10.4 / 13 / 16.25 / 20.3 / 25.4 / 31.7 / 39.7 / 49.6 / 62.
- Cover: logo and meta on top, the client's name, the intro, and a dark band
  with the key numbers. Summary page: severity counts, the snapshot numbers and
  the three fixes to start with, all in one column. One finding a page in cards
  sized to the screenshot's shape. Closing page with the lime box at the bottom.

Every helper escapes the text it is given. The only strings inserted raw are
the column headings of finding_block, which are fixed copy owned by the caller.
"""
import base64
import os
import re
from html import escape

# The deck's colours.
BLUE = "#1542CC"
NAVY = "#122542"
LIME = "#D8F564"
OFFWHITE = "#EDEDE9"
ORANGE = "#FF8901"
ORANGE_2 = "#FC9E2B"
MUSTARD = "#E3B44C"
INK_SOFT = "#3d465c"

# The names the reports use (kept so callers do not change).
INK = NAVY
DARK = BLUE        # the closing page and dark boxes
CREAM = OFFWHITE   # inner page background
PANEL = "#d6d6cf"  # rules, borders, the plain tag
ACCENT = BLUE      # labels, numbers, big stats
GREEN = BLUE       # the "what works" bullet
PEACH = LIME       # small labels on dark backgrounds

BRAND = "MMGA Agency"
BRAND_LINE = "MMGA Agency - mmga.agency"
PREPARED_BY = "Prepared by MMGA Agency, Mumbai"

# Severity tag text by impact, and the impact class (t-serious is the orange tag).
TAG = {"serious": "Fix first", "moderate": "Next", "minor": "Worth doing"}
SEVERITY_COLOUR = {"serious": ORANGE, "moderate": BLUE, "minor": NAVY}

_ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def _data_uri(name: str, mime: str) -> str:
    """An asset as a data URI, or "" when the file is missing (the PDF still renders)."""
    try:
        with open(os.path.join(_ASSETS, name), "rb") as fh:
            return f"data:{mime};base64," + base64.b64encode(fh.read()).decode("ascii")
    except OSError:
        return ""


_FONT = _data_uri("Staatliches-Regular.ttf", "font/ttf")
LOGO_WHITE = _data_uri("mmga-logo-white.png", "image/png")
LOGO_NAVY = _data_uri("mmga-logo-navy.png", "image/png")

HEAD = "'Staatliches', Impact, 'Arial Narrow', sans-serif"
# Numbers: a heavy sans (Staatliches draws "1" like a capital I).
NUMS = "'Arial Black', 'Helvetica Neue', Helvetica, Arial, sans-serif"
BODY = "'Helvetica Neue', Helvetica, Arial, 'Liberation Sans', sans-serif"

_FONT_FACE = (f"@font-face {{ font-family:'Staatliches'; src:url('{_FONT}') format('truetype'); "
              "font-weight:normal; font-style:normal; }}" if _FONT else "")

CSS = _FONT_FACE + f"""
@page {{ size: A4; margin: 0; }}
* {{ box-sizing: border-box; }}
body {{ margin:0; font-family:{BODY}; color:{INK}; background:{CREAM}; -webkit-font-smoothing:antialiased; }}
.page {{ width:210mm; height:297mm; padding:18mm 18mm 20mm; position:relative; overflow:hidden;
         page-break-after:always; background:{CREAM}; }}
.page:before {{ content:''; position:absolute; left:0; right:0; top:0; height:4.2mm; background:{BLUE}; }}
.page .mark {{ position:absolute; top:8.5mm; right:18mm; width:14mm; height:8mm; z-index:2;
               background:url('{LOGO_NAVY}') no-repeat right center / contain; }}
.page.dark .mark {{ background-image:url('{LOGO_WHITE}'); }}
.page.dark {{ background:{BLUE}; color:#fff; }}
.page.dark:before {{ background:{LIME}; }}
.page.dark:before {{ z-index:2; }}
.page.dark:after {{ content:''; position:absolute; width:160mm; height:160mm; border-radius:50%;
                    right:-62mm; bottom:-58mm; background:#0446F1; opacity:.55; }}
.page.dark > *:not(.footer):not(.mark) {{ position:relative; z-index:1; }}

/* type: 3+ levels made by size, weight and colour */
.kicker {{ font-size:10.4pt; font-weight:bold; letter-spacing:2.4px; text-transform:uppercase; color:{BLUE}; margin:0 0 4.2mm; }}
.dark .kicker {{ color:{LIME}; }}
h1, h2 {{ font-family:{HEAD}; font-weight:normal; }}
.num, .first li:before, .big-n, .dg {{ font-family:{NUMS}; font-weight:900; letter-spacing:-0.04em; }}
h1 {{ font-size:49.6pt; line-height:0.95; margin:0 0 6.35mm; text-transform:uppercase; letter-spacing:0.5px; color:{NAVY}; }}
.dark h1 {{ color:{LIME}; }}
h1.big {{ font-size:62pt; color:#fff; text-shadow:1.6mm 1.6mm 0 #000; margin:0 0 4.2mm; }}
h2 {{ font-size:25.4pt; line-height:1.02; margin:1mm 0 0; text-transform:uppercase; letter-spacing:0.4px; color:{NAVY}; }}
h4 {{ font-size:10.4pt; letter-spacing:2px; text-transform:uppercase; color:{BLUE}; margin:0 0 2.1mm; }}
p {{ font-size:13pt; line-height:1.5; margin:0 0 4.2mm; }}
.lead {{ font-size:16.25pt; line-height:1.45; max-width:160mm; color:{NAVY}; }}
.tagline {{ font-style:italic; }}
.cap {{ font-size:10.4pt; color:{INK_SOFT}; margin:2.1mm 0 0; font-style:italic; line-height:1.4; }}
.dark .cap {{ color:#dfe6ff; }}

/* footer */
.footer {{ position:absolute; left:18mm; right:18mm; bottom:9mm; display:flex; align-items:center; gap:5mm;
           font-size:9pt; letter-spacing:1px; text-transform:uppercase; color:{INK_SOFT}; z-index:2; }}
.footer .rule {{ flex:1; height:0.3mm; background:#b9b9b2; }}
.footer > span:last-child {{ margin-left:auto; }}
.dark .footer {{ color:#dfe6ff; }} .dark .footer .rule {{ background:rgba(255,255,255,.35); }}

/* the website report's blocks (kept) */
.finding {{ margin-bottom:8.5mm; }}
.fhead {{ display:flex; gap:6.35mm; align-items:flex-start; margin-bottom:4.2mm; }}
.num {{ font-size:46pt; color:{BLUE}; line-height:0.9; min-width:17mm; }}
.tag {{ display:inline-block; font-size:9pt; font-weight:bold; letter-spacing:1.5px; text-transform:uppercase;
        padding:1mm 3mm; border-radius:10mm; background:{LIME}; color:{NAVY}; }}
.tag.t-serious {{ background:{ORANGE}; color:{NAVY}; }}
.tag.t-minor {{ background:transparent; border:0.3mm solid {PANEL}; }}
.cols {{ display:flex; gap:8.5mm; }} .cols > div {{ flex:1; }}
.box {{ background:{NAVY}; color:#fff; border-radius:4.2mm; padding:8.5mm; }}
.box h4 {{ color:{LIME}; }}
.box p {{ color:#fff; }}
.ok {{ list-style:none; padding:0; margin:0; }}
.ok li {{ font-size:13pt; line-height:1.45; padding:2.1mm 0 2.1mm 7mm; border-bottom:1px solid {PANEL}; position:relative; }}
.ok li:before {{ content:''; position:absolute; left:0; top:4.6mm; width:2.6mm; height:2.6mm; border-radius:50%; background:{GREEN}; }}
.first {{ counter-reset:n; list-style:none; padding:0; margin:0; }}
.first li {{ position:relative; padding:0 0 6.35mm 16.9mm; font-size:13pt; line-height:1.45; }}
.first li:before {{ counter-increment:n; content:counter(n,decimal-leading-zero); position:absolute; left:0; top:-1.6mm;
                    font-size:31.7pt; line-height:1; color:{LIME}; }}
.first b {{ display:block; font-size:16.25pt; line-height:1.3; margin-bottom:1mm; }}
.tight .first li {{ font-size:11.5pt; padding-bottom:4.2mm; }} .tight .first b {{ font-size:13pt; }}
.app li {{ font-size:13pt; line-height:1.45; margin-bottom:3mm; }}
.sitebox {{ display:block; margin-top:8.5mm; border:0.5mm solid {LIME}; border-radius:4.2mm; padding:6.35mm 8mm;
  color:#fff; text-decoration:none; }}
.sitebox span {{ display:block; font-size:10.4pt; font-weight:bold; letter-spacing:2px; text-transform:uppercase; color:{LIME}; }}
.sitebox b {{ display:block; font-size:16.25pt; margin:2mm 0; }}
.sitebox i {{ display:block; font-style:normal; font-size:13pt; color:{LIME}; text-decoration:underline; word-break:break-all; }}
.cta {{ background:{LIME}; color:{NAVY}; border-radius:4.2mm; padding:8.5mm 10mm; margin-top:8.5mm; }}
.cta p {{ color:{NAVY}; font-size:14.5pt; margin:0 0 2.1mm; }} .cta h2 {{ color:{NAVY}; margin:0 0 3mm; font-size:31.7pt; }}

/* cover */
.page.cover {{ background:linear-gradient(135deg, {ORANGE} 0%, {ORANGE_2} 55%, {MUSTARD} 100%); color:{NAVY};
               display:flex; flex-direction:column; padding-bottom:0; }}
.page.cover:before {{ display:none; }}
.cover .cv-top {{ display:flex; justify-content:space-between; align-items:flex-start; }}
.cover .logo {{ width:58mm; height:33mm; background:url('{LOGO_WHITE}') no-repeat left top / contain; }}
.cover .cv-meta {{ text-align:right; font-size:10.4pt; font-weight:bold; letter-spacing:2px; text-transform:uppercase;
                   line-height:1.6; color:{NAVY}; }}
.cover .cv-main {{ margin-top:27mm; }}
.cover .cv-main .kicker {{ color:{NAVY}; }}
.cover .cv-sub {{ font-size:16.25pt; letter-spacing:3px; text-transform:uppercase; font-weight:bold; color:{NAVY}; margin:0 0 8.5mm; }}
.cover .cv-intro {{ font-size:16.25pt; line-height:1.45; font-style:italic; color:{NAVY}; max-width:140mm;
                    border-left:1.2mm solid {NAVY}; padding-left:6.35mm; }}
.cover .cv-band {{ margin:auto -18mm 0; background:#0b0b0b; color:#fff; padding:22mm 18mm 9mm;
                   clip-path:polygon(0 22%, 100% 0, 100% 100%, 0 100%); }}
.cover .cv-stats {{ display:flex; gap:8.5mm; margin-bottom:12.7mm; }}
.cover .cv-stat {{ flex:1; border-top:0.6mm solid rgba(255,255,255,.35); padding-top:4.2mm; }}
.cover .cv-stat .big-n {{ display:block; font-size:49.6pt; line-height:0.9; color:{LIME}; }}
.cover .cv-stat span:last-child {{ display:block; margin-top:2.1mm; font-size:10.4pt; letter-spacing:1.6px;
                                   text-transform:uppercase; font-weight:bold; color:#fff; }}
.cover .cv-foot {{ display:flex; justify-content:space-between; font-size:9pt; letter-spacing:1px;
                   text-transform:uppercase; color:#cfcfcf; }}

/* summary page */
.sevrow {{ display:flex; gap:6.35mm; margin:0 0 10.6mm; }}
.sev {{ flex:1; border-top:1.2mm solid {NAVY}; padding-top:3.2mm; }}
.sev .big-n {{ display:block; font-size:39.7pt; line-height:0.95; }}
.sev span:last-child {{ font-size:10.4pt; font-weight:bold; letter-spacing:1.6px; text-transform:uppercase; color:{INK_SOFT}; }}
.snap {{ margin:0 0 10.6mm; }}
.snap .nums {{ display:flex; gap:6.35mm; margin-top:2.1mm; }}
.snap .nums div {{ flex:1; }}
.snap .nums .big-n {{ display:block; font-size:39.7pt; line-height:0.95; color:{BLUE}; }}
.snap .nums span:last-child {{ font-size:10.4pt; font-weight:bold; letter-spacing:1.6px; text-transform:uppercase; color:{INK_SOFT}; }}
.snap .lines {{ margin-top:4.2mm; }}
.snap .lines p {{ margin:0 0 1.6mm; font-size:13pt; }}
.snap .lines b {{ font-size:10.4pt; letter-spacing:1.6px; text-transform:uppercase; color:{INK_SOFT}; margin-right:2.1mm; }}
.startbox {{ background:{NAVY}; color:#fff; border-radius:4.2mm; padding:8.5mm 8.5mm 2.1mm; }}
.startbox h4 {{ color:{LIME}; margin-bottom:6.35mm; }}
"""


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December")


def _readable_date(text: str) -> str:
    """'2026-11-23' -> '23 November 2026'; anything else unchanged."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", (text or "").strip())
    if not m or not 1 <= int(m.group(2)) <= 12:
        return text
    return f"{int(m.group(3))} {_MONTHS[int(m.group(2)) - 1]} {m.group(1)}"


def _digits(text: str) -> str:
    """Escaped heading text with every run of digits in the number face."""
    return re.sub(r"\d+", lambda m: f'<span class="dg">{m.group(0)}</span>', escape(text or ""))


def footer(left: str, right) -> str:
    """The page footer: brand on the left, a thin rule, a two digit page number (or any text) on the right."""
    right = f"{right:02d}" if isinstance(right, int) else escape(str(right))
    return f'<div class="footer"><span>{escape(left)}</span><span class="rule"></span><span>{right}</span></div>'


def _mark() -> str:
    """The small MMGA logo in the top right corner of an inner page (drawn from the
    stylesheet: one copy of the image per PDF, and <img> stays the audit's screenshots)."""
    return '<div class="mark"></div>' if (LOGO_WHITE and LOGO_NAVY) else ""


def page(inner: str, *, dark: bool = False, cls: str = "") -> str:
    classes = "page" + (" dark" if dark else "") + (f" {cls}" if cls else "")
    return f'<section class="{classes}">{_mark()}{inner}</section>'


def cover(*, kicker: str, name: str, subline: str, intro: str, footer_right: str,
          stats: list[tuple[str, str]] | None = None) -> str:
    """The orange first page: the white logo and the audit type and date on top,
    'A free review for', the client's name with the deck's black shadow, the
    handle or website, the intro, and a dark band with up to three key numbers
    (value, label) and the prepared-by line. kicker is "<type> - <date>" or
    "<type> · <date>"; it is split into two lines on the top right."""
    parts = [_readable_date(p) for p in re.split(r"\s+[·-]\s+", kicker or "", maxsplit=1)]
    meta = "<br>".join(escape(p) for p in parts if p)
    logo = '<div class="logo"></div>' if LOGO_WHITE else ""
    nums = [(v, l) for v, l in (stats or []) if str(v).strip()][:3]
    if not nums and footer_right:
        nums = [(footer_right.split(" ", 1)[0], footer_right.split(" ", 1)[1] if " " in footer_right else "")]
    stat_html = "".join(f'<div class="cv-stat"><span class="big-n">{escape(str(v))}</span><span>{escape(l)}</span></div>'
                        for v, l in nums)
    return (
        '<section class="page cover">'
        f'<div class="cv-top">{logo}<div class="cv-meta">{meta}</div></div>'
        '<div class="cv-main"><p class="kicker">A free review for</p>'
        f'<h1 class="big">{_digits(name)}</h1>'
        f'<p class="cv-sub">{escape(subline)}</p>'
        f'<p class="cv-intro">{escape(intro)}</p></div>'
        f'<div class="cv-band"><div class="cv-stats">{stat_html}</div>'
        f'<div class="cv-foot"><span>{escape(PREPARED_BY)}</span><span>{escape(footer_right)}</span></div></div>'
        '</section>'
    )


def first_list(items: list[tuple[str, str]]) -> str:
    """The numbered 01/02/03 list (white text, for the navy box and the blue closing page)."""
    lis = "".join(f"<li><b>{escape(t)}</b>{escape(x)}</li>" if x else f"<li><b>{escape(t)}</b></li>"
                  for t, x in items)
    return f'<ol class="first" style="color:#fff">{lis}</ol>'


def summary_page(*, title: str, lead: str, severities: list[tuple[str, int]],
                 snapshot_nums: list[tuple[str, str]], snapshot_lines: list[tuple[str, str]],
                 steps: list[tuple[str, str]], number: int, tight: bool = False) -> str:
    """The short version: the headline, one lead paragraph, the count per
    severity, the profile numbers, and the fixes to start with, one column."""
    sev = "".join(
        f'<div class="sev" style="border-top-color:{SEVERITY_COLOUR.get(k, NAVY)}">'
        f'<span class="big-n" style="color:{SEVERITY_COLOUR.get(k, NAVY)}">{n}</span><span>{escape(TAG.get(k, k))}</span></div>'
        for k, n in severities)
    snap = ""
    if snapshot_nums or snapshot_lines:
        nums = "".join(f'<div><span class="big-n">{escape(v)}</span><span>{escape(k)}</span></div>' for k, v in snapshot_nums)
        lines = "".join(f"<p><b>{escape(k)}</b>{escape(v)}</p>" for k, v in snapshot_lines)
        snap = (f'<div class="snap"><h4>Profile snapshot</h4>'
                + (f'<div class="nums">{nums}</div>' if nums else "")
                + (f'<div class="lines">{lines}</div>' if lines else "")
                + '<p class="cap">Numbers as read from the profile on the day of this audit.</p></div>')
    box = (f'<div class="startbox{" tight" if tight else ""}"><h4>Do these first</h4>{first_list(steps)}</div>')
    return page(
        '<p class="kicker">The short version</p>'
        f'<h1>{_digits(title)}</h1>'
        f'<p class="lead">{escape(lead)}</p>'
        f'<div class="sevrow">{sev}</div>{snap}{box}'
        + footer(BRAND, number))


def finding_block(*, number: int, impact: str, title: str,
                  columns: list[list[tuple[str, str]]], extra: str = "", tag: str = "") -> str:
    """One numbered finding: big blue number, severity tag, condensed title and
    side by side columns of (heading, text). Headings are fixed copy, inserted raw."""
    tag = tag or TAG.get(impact, "Next")
    cols = "".join("<div>" + "".join(f"<h4>{h}</h4><p>{escape(t)}</p>" for h, t in col) + "</div>"
                   for col in columns)
    return (
        f'<div class="finding"><div class="fhead"><span class="num">{number:02d}</span>'
        f'<div><span class="tag t-{escape(impact)}">{escape(tag)}</span>'
        f'<h2>{escape(title)}</h2></div></div>'
        f'<div class="cols">{cols}</div>{extra}</div>'
    )


def cta_text(contact_email: str) -> str:
    contact = escape(contact_email or "")
    reply = "Reply to this email" if not contact else f"Reply to this email or write to {contact}"
    return (f"{reply} and we'll send a fixed quote for whichever part you'd like to start with. "
            "No call needed.")


def closing_page(steps: list[tuple[str, str]], *, contact_email: str, number: int, sign: str = "",
                 site_url: str = "") -> str:
    """The blue last page: 'What we'd do first' as 01/02/03, and the lime box held
    at the bottom of the page. Long fixes get smaller type, and past that the
    titles only (each fix is on its finding's page anyway)."""
    sign_html = f"<p><b>{escape(sign)}</b></p>" if sign else ""
    total = sum(len(t) + len(x) for t, x in steps)
    if total > 900:
        steps, tight = [(t, "") for t, _ in steps], False
    else:
        tight = total > 480
    tight_cls = ' class="tight"' if tight else ""
    site = ""
    if site_url.startswith("https://"):
        shown = escape(site_url.split("://", 1)[1].rstrip("/"))
        site = (f'<a class="sitebox" href="{escape(site_url, quote=True)}"><span>See how it could look</span>'
                f'<b>We built a small concept site with these fixes</b><i>{shown}</i></a>')
    return page(
        '<div style="display:flex;flex-direction:column;height:100%">'
        "<p class=\"kicker\">Where to start</p><h1>What we'd do first</h1>"
        + f'<div{tight_cls} style="margin-top:4.2mm">' + first_list(steps) + "</div>"
        + site + '<div class="cta" style="margin-top:auto;margin-bottom:6.35mm"><h2>Want us to do it?</h2>'
        + f'<p>{cta_text(contact_email)}</p>{sign_html}</div></div>'
        + footer(BRAND_LINE, number), dark=True)


# ---- one finding a page, in cards (owner's mock, 2026-11-26): big number and
# severity, a large bold title, the marked screenshot sized to its own shape,
# and three cards (found / why / do) with icons over an orange diagonal band.
_ICONS = {
    "found": ('<svg viewBox="0 0 24 24" width="100%" height="100%"><rect x="3" y="13" width="4" height="8" rx="1"/>'
              '<rect x="10" y="8" width="4" height="13" rx="1"/><rect x="17" y="3" width="4" height="18" rx="1"/></svg>'),
    "why": ('<svg viewBox="0 0 24 24" width="100%" height="100%" fill="none" stroke-width="2.4">'
            '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r="1" fill="currentColor"/></svg>'),
    "do": ('<svg viewBox="0 0 24 24" width="100%" height="100%" fill="none" stroke-width="2.6" stroke-linecap="round" '
           'stroke-linejoin="round"><circle cx="12" cy="12" r="9.5"/><path d="M7.5 12.5l3 3 6-6.5"/></svg>'),
}

FINDING_PAGE_CSS = f"""
.fp {{ display:flex; flex-direction:column; height:100%; position:relative; }}
.fp .band {{ position:absolute; left:-18mm; right:-18mm; top:var(--bandtop, 118mm); bottom:-22mm; z-index:0;
             background:linear-gradient(135deg, {ORANGE} 0%, {ORANGE_2} 100%);
             clip-path:polygon(72% 0, 100% 0, 100% 78%, 0 100%, 0 86%); }}
.fp > *:not(.band) {{ position:relative; z-index:1; }}
.fp .fphead {{ display:flex; align-items:center; gap:5mm; margin:2.1mm 0 4.2mm; padding-right:18mm; }}
.fp .fpnum {{ font-family:{NUMS}; font-weight:900; letter-spacing:-0.05em; font-size:58pt; line-height:0.85; color:{ORANGE}; }}
.fp .fpsev {{ border-left:0.4mm solid #b9b9b2; padding-left:5mm; font-size:10.4pt; font-weight:bold;
              letter-spacing:3px; text-transform:uppercase; color:{NAVY}; }}
.fp .fpsev.t-serious {{ color:{ORANGE}; }}
.fp .fpsev.t-moderate {{ color:{BLUE}; }}
.fp .fpof {{ margin-left:auto; font-size:10.4pt; letter-spacing:1.6px; text-transform:uppercase; color:{INK_SOFT}; }}
.fp h2.fptitle {{ font-family:{BODY}; font-weight:bold; text-transform:none; letter-spacing:-0.6px; color:#111;
                  font-size:var(--tsize, 31.7pt); line-height:1.1; margin:0 0 8.5mm; max-width:165mm; }}
.fp .grid {{ display:grid; grid-template-columns:var(--cols, 1fr 1fr); gap:5mm; align-items:stretch; }}
.fp .grid.halves {{ grid-template-columns:1fr 1fr; margin-top:5mm; }}
.fp .grid.portrait {{ grid-template-columns:4fr 8fr; }}
.fp .grid.portrait .shotcard {{ grid-row:1 / span 3; }}
.fp .grid.portrait .card {{ grid-column:2; }}
.fp .grid .wide {{ grid-column:1 / span 2; }}
.fp .card {{ background:#fff; border-radius:4.2mm; padding:6.35mm 6.35mm; box-shadow:0 0.8mm 3mm rgba(18,37,66,.10); }}
.fp .card h4 {{ display:flex; align-items:center; gap:2.5mm; color:{ORANGE}; font-size:10.4pt; margin:0 0 3.2mm; }}
.fp .card h4 .ic {{ width:6.35mm; height:6.35mm; flex:none; color:{ORANGE}; fill:{ORANGE}; stroke:{ORANGE}; }}
.fp .card h4 .ic svg {{ fill:inherit; stroke:inherit; }}
.fp .card h4 .ic svg[fill="none"] {{ fill:none; }}
.fp .card h4 .ic svg circle[fill="currentColor"] {{ fill:{ORANGE}; }}
.fp .card p {{ font-size:var(--bsize, 13pt); line-height:1.45; margin:0; color:{NAVY}; }}
.fp .card.wide p {{ font-size:calc(var(--bsize, 13pt) * 1.12); }}
.fp .card p b.hl, .fp .card li b.hl {{ color:{ORANGE}; }}
.fp .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:5mm; align-items:start; }}
.fp .colL {{ display:flex; flex-direction:column; gap:5mm; }}
.fp figure.shotwide {{ margin:5mm 0 0; flex:1 1 0; min-height:38mm; display:flex; flex-direction:column; background:#fff;
  border-radius:4.2mm; padding:3.2mm; box-shadow:0 0.8mm 3mm rgba(18,37,66,.10); }}
.fp figure.shotwide img {{ flex:1 1 0; min-height:0; width:100%; object-fit:contain; border-radius:2mm; box-shadow:none; }}
.fp figure.shotwide figcaption {{ flex:none; margin-top:2mm; font-size:10.4pt; color:{NAVY}; text-align:left; }}
.fp .card.pair .sec + .sec {{ margin-top:4.5mm; padding-top:4.5mm; border-top:0.3mm solid rgba(18,37,66,.12); }}
.fp .card ul.pts {{ list-style:none; margin:0; padding:0; }}
.fp .card ul.pts li {{ position:relative; padding-left:5mm; margin:0 0 2.2mm; font-size:var(--bsize, 13pt); line-height:1.42;
  color:{NAVY}; text-align:justify; text-justify:inter-word; hyphens:auto; -webkit-hyphens:auto; text-wrap:pretty; }}
.fp .card ul.pts li:last-child {{ margin-bottom:0; }}
.fp .card ul.pts li:before {{ content:""; position:absolute; left:0; top:.52em; width:2mm; height:2mm; border-radius:50%; background:{ORANGE}; }}
.fp .card.wide ul.pts li {{ font-size:calc(var(--bsize, 13pt) * 1.08); }}
.fp .shotcard {{ background:#fff; border-radius:4.2mm; padding:3.2mm; box-shadow:0 0.8mm 3mm rgba(18,37,66,.10);
                 display:flex; flex-direction:column; justify-content:center; }}
.fp .shotcard img {{ width:100%; height:auto; max-height:var(--shoth, 90mm); object-fit:contain;
                     border-radius:2.5mm; display:block; margin:0 auto; }}
.fp .shotcard .cap {{ margin:2.1mm 1mm 0; font-size:10.4pt; }}
.fp .strip {{ display:flex; gap:5mm; margin-top:5mm; }}
.fp .strip figure {{ flex:1; margin:0; background:#fff; border-radius:4.2mm; padding:3.2mm; box-shadow:0 0.8mm 3mm rgba(18,37,66,.10); }}
.fp .strip img {{ width:100%; height:44mm; object-fit:contain; display:block; border-radius:2mm; }}
.fp .strip .cap {{ margin:1.6mm 1mm 0; font-size:10.4pt; }}
"""

_NUM_RE = re.compile(r"(?<![A-Za-z])(?:\d[\d,.]*\d|\d)(?![A-Za-z])")


def _highlight(text: str) -> str:
    """Escaped text with every number in bold orange (numbers come from the audit's
    recorded numbers). quote=False keeps apostrophes literal: an escaped &#x27; has
    digits the highlight would break."""
    return _NUM_RE.sub(lambda m: f'<b class="hl">{m.group(0)}</b>', escape(text or "", quote=False))


_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
MAX_POINTS = 3


def bullet_points(text: str) -> list[str]:
    """Split a finding's text into short points: one per sentence, a long
    sentence at its first ';' or ', then', at most MAX_POINTS."""
    pts: list[str] = []
    for sent in _SENT_RE.split((text or "").strip()):
        sent = sent.strip()
        if not sent:
            continue
        if len(sent) > 120:
            m = re.search(r"; |, then | and then ", sent)
            if m and 30 < m.start() < len(sent) - 25:
                a, b = sent[:m.start()], sent[m.end():]
                pts += [a.strip().rstrip(",;") + ".", b[:1].upper() + b[1:]]
                continue
        pts.append(sent)
    return pts[:MAX_POINTS] or [text.strip()]


def _card(kind: str, heading: str, text: str, *, wide: bool = False) -> str:
    items = "".join(f"<li>{_highlight(pt)}</li>" for pt in bullet_points(text))
    return (f'<div class="card{" wide" if wide else ""}"><h4><span class="ic">{_ICONS[kind]}</span>{escape(heading)}</h4>'
            f'<ul class="pts">{items}</ul></div>')


def _card_pair(first: tuple[str, str, str], second: tuple[str, str, str]) -> str:
    """One card holding two headed sections ((kind, heading, text) each): the
    problem and how it affects the business read as one thought."""
    def section(kind: str, heading: str, text: str) -> str:
        items = "".join(f"<li>{_highlight(pt)}</li>" for pt in bullet_points(text))
        return (f'<div class="sec"><h4><span class="ic">{_ICONS[kind]}</span>{escape(heading)}</h4>'
                f'<ul class="pts">{items}</ul></div>')
    return f'<div class="card pair">{section(*first)}{section(*second)}</div>'


def _figure(src: str, caption: str, cls: str) -> str:
    cap = f'<figcaption class="cap">{escape(caption)}</figcaption>' if caption else ""
    return f'<figure class="{cls}" style="margin:0"><img src="{src}" alt="">{cap}</figure>'


def footer_line(left: str, right) -> str:
    """Kept for callers: the same footer as footer() (brand, rule, page number)."""
    return footer(left, right)


def finding_page(*, number: int, impact: str, tag: str, title: str, found: str, why: str, fix: str,
                 shot: dict | None = None, extras: list[dict] | None = None,
                 body_pt: float = 13, title_pt: float = 31.7, shot_mm: float = 90, page_number: int = 0,
                 cols: str = "1fr 1fr", of_total: int = 0, layout: str = "split") -> str:
    """One finding on its own page in the card layout. shot / extras: {"src": data URI
    (already checked by the caller), "caption": text}. Sizes and the column split
    (cols, sized to the screenshot's shape) come from the caller's fit."""
    left = _card_pair(("found", "The problem", found), ("why", "How it affects you", why))
    right = _card("do", "The fix", fix)
    grids = f'<div class="grid2"><div class="colL">{left}</div><div class="colR">{right}</div></div>'
    if shot:
        grids += _figure(shot["src"], shot.get("caption") or "", "shotwide")
    strip = ""
    if extras:
        strip = '<div class="strip">' + "".join(_figure(e["src"], e.get("caption") or "", "x") for e in extras) + "</div>"
    style = f"--bsize:{body_pt}pt;--tsize:{title_pt}pt;--shoth:{shot_mm}mm;--cols:{cols}"
    of = f'<span class="fpof">Finding {number} of {of_total}</span>' if of_total else ""
    inner = (f'<div class="fp" style="{style}"><div class="band"></div>'
             f'<div class="fphead"><span class="fpnum">{number:02d}</span>'
             f'<span class="fpsev t-{escape(impact)}">{escape(tag)}</span>{of}</div>'
             f'<h2 class="fptitle">{escape(title)}</h2>'
             f'{grids}{strip}</div>'
             + footer(BRAND, page_number))
    return page(inner)


def document(title: str, pages: list[str], *, extra_css: str = "") -> str:
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<title>{escape(title)}</title><style>{CSS}{extra_css}</style></head>'
            f'<body>{"".join(pages)}</body></html>')
