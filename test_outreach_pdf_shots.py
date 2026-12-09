"""Marked audit screenshots in the outreach client PDF (2026-11-23).

Each finding of the long PDF shows its own screenshots (inline data URIs,
never a path or a URL) with a copy checked caption under them; screenshots
not linked to a finding go in a short "More evidence" section. Captions are
checked at upload with the audit copy rules; the day 1 email never carries
an image.
"""
import base64
import io
import os
import re
from io import BytesIO

import pytest
from PIL import Image

import test_social_pdf
from outreach import audits, service, store
from reporting import report as reporting_report
from reporting import social_pdf
from test_outreach_routes import _audit, _create, _queueable, _save_audit, env  # noqa: F401 (fixture)

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_URI = re.compile(r'<img[^>]+src="(data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=]+)"')


def _png(color=(225, 29, 72), size=(40, 30)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _src(data: bytes, mime="image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def _shot(caption="The bio link marked in red", w=1200, h=800, color=(225, 29, 72)):
    return {"src": _src(_png(color)), "width": w, "height": h, "caption": caption}


def _long(issues, **over):
    return test_social_pdf.body("long", issues=issues, **over)


def _upload(client, lead_id, data=None, caption="", finding=None):
    body = {"filename": "a.png", "caption": caption,
            "content_base64": base64.b64encode(data or _png()).decode()}
    if finding is not None:
        body["finding"] = finding
    return client.post(f"/api/outreach/leads/{lead_id}/audit/screenshots", json=body)


# ---------------------------------------------------------------- the builder

def test_finding_shows_its_screenshot_and_caption_under_its_text():
    issues = [dict(i) for i in test_social_pdf.ISSUES]
    high = next(i for i in issues if i["severity"] == "high")
    high["shots"] = [_shot("The broken link in the bio")]
    html = social_pdf.build_long_html(_long(issues))
    srcs = DATA_URI.findall(html)
    assert len(srcs) == 1
    # on the finding's own page (card layout: one finding a page, the screenshot in its card)
    own = next(pg for pg in html.split('<section class="page')[1:] if high["detail"] in pg)
    assert srcs[0] in own and "The broken link in the bio" in own
    assert sum(srcs[0] in pg for pg in html.split('<section class="page')[1:]) == 1
    assert "file:" not in html and "http://" not in html.replace("https://", "")


def test_findings_without_screenshots_render_unchanged():
    plain = social_pdf.build_long_html(_long(test_social_pdf.ISSUES), sender_name="K", sender_email="a@b.example")
    empty = [dict(i, shots=[]) for i in test_social_pdf.ISSUES]
    assert social_pdf.build_long_html(_long(empty), sender_name="K", sender_email="a@b.example") == plain
    assert social_pdf.build_long_html(_long(test_social_pdf.ISSUES, more_shots=[]),
                                      sender_name="K", sender_email="a@b.example") == plain
    assert "<img" not in plain and "More evidence" not in plain


def test_unlinked_screenshots_get_a_more_evidence_section_at_the_end():
    html = social_pdf.build_long_html(_long(test_social_pdf.ISSUES, more_shots=[_shot("The grid on a phone")]))
    assert "More evidence" in html
    more = html.index("More evidence")
    assert more > html.rindex('class="fp"')
    assert more < html.index("What we'd do first")
    assert len(DATA_URI.findall(html)) == 1 and "The grid on a phone" in html[more:]


def test_at_most_three_per_finding_and_twelve_in_total():
    issues = [dict(test_social_pdf.ISSUES[0], label=f"Finding {k}", shots=[_shot(f"cap {k}.{j}") for j in range(5)])
              for k in range(6)]
    html = social_pdf.build_long_html(_long(issues, more_shots=[_shot("extra")] * 4))
    assert len(DATA_URI.findall(html)) == social_pdf.MAX_PDF_SHOTS == 12
    assert "cap 0.2" in html and "cap 0.3" not in html
    assert "More evidence" not in html  # the total cap is used up by the findings


def test_tall_screenshots_are_capped_so_a_page_never_clips_them():
    issues = [dict(test_social_pdf.ISSUES[1], shots=[_shot(w=1080, h=2400)] * 3)]
    html = social_pdf.build_long_html(_long(issues))
    for w, h in re.findall(r'<img[^>]+style="width:([\d.]+)mm;height:([\d.]+)mm', html):
        assert float(w) <= 170 and float(h) <= social_pdf.SHOT_MAX_H_MM


def test_caption_and_src_are_escaped_or_refused():
    evil = '<script>alert(1)</script>"><img src=x onerror=alert(1)>'
    issues = [dict(test_social_pdf.ISSUES[1], shots=[_shot(evil),
                                                    dict(_shot(), src="https://evil.example/x.png"),
                                                    dict(_shot(), src="file:///etc/passwd")])]
    html = social_pdf.build_long_html(_long(issues))
    assert "<script>" not in html and "onerror=alert(1)>" not in html
    assert "&lt;script&gt;" in html
    assert "evil.example" not in html and "file:" not in html
    assert len(DATA_URI.findall(html)) == 1


# ---------------------------------------------------------------- caption rules at upload

@pytest.mark.parametrize("caption, needle", [
    ("The bio link - marked", "dash"),
    ("The bio link \U0001F525", "emoji"),
    ("Only 4321 people saw this", "4321"),
    ("Starter pricing is on the page", "pricing"),
    ("x" * 121, "120"),
])
def test_a_caption_that_breaks_the_copy_rules_is_refused_at_upload(env, caption, needle):
    lead_id = _queueable(env)
    r = _upload(env, lead_id, caption=caption, finding=1)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "audit_rules" and detail["message"]
    assert any(p.startswith("caption") and needle in p for p in detail["problems"]), detail["problems"]
    assert audits.get_audits(lead_id)["manual"]["screenshots"] == []


def test_a_caption_with_a_recorded_number_is_fine(env):
    lead_id = _queueable(env)
    r = _upload(env, lead_id, caption="12,400 followers on the profile", finding=2)
    assert r.status_code == 200, r.text


def test_screenshots_cannot_change_while_the_lead_is_in_its_sequence(env):
    lead_id = _queueable(env)
    store.update_lead(lead_id, status="sent_1")
    r = _upload(env, lead_id, caption="ok", finding=1)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "lead_in_sequence"


def test_a_screenshot_added_after_queueing_puts_the_lead_back_to_ready(env):
    lead_id = _queueable(env)
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    queued = store.get_lead(lead_id)
    assert queued["status"] == "queued" and queued["pdf_path"]
    r = _upload(env, lead_id, caption="The bio link", finding=1)
    assert r.status_code == 200, r.text
    lead = store.get_lead(lead_id)
    assert lead["status"] == "ready" and lead["pdf_path"] is None and lead["body_1"] is None
    assert not os.path.exists(queued["pdf_path"])
    # the same file again with a new caption is a change too
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    r = _upload(env, lead_id, caption="The bio link again", finding=2)
    assert r.status_code == 200 and store.get_lead(lead_id)["status"] == "ready"


# ---------------------------------------------------------------- queue builds the PDF with them

def test_queue_puts_each_screenshot_under_its_finding_and_none_in_the_day1_email(env):
    lead_id = _queueable(env)
    assert _upload(env, lead_id, _png((10, 200, 10)), caption="The old gift page link", finding=1).status_code == 200
    assert _upload(env, lead_id, _png((10, 10, 200)), caption="A reel from another account", finding=3).status_code == 200
    assert _upload(env, lead_id, _png((200, 200, 10)), caption="The full profile", finding=None).status_code == 200
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 200, r.text
    html = env.rendered[-1]["html"]
    assert len(DATA_URI.findall(html)) == 3
    first = html.index("Tapping the link in the bio lands on last season")
    gift = html.index("The old gift page link")
    contact = html.index("The phone line in the bio stops halfway")
    reel = html.index("A reel from another account")
    # each screenshot sits in its finding's card (left of the finding's text), findings in order
    assert gift < first < contact < reel < html.index("More evidence") < html.index("The full profile")
    lead = store.get_lead(lead_id)
    for text in (lead["body_1"], lead["subject_1"], lead["body_2"]):
        assert "data:image" not in text and "<img" not in text
        assert "gift page link" not in text and "The full profile" not in text


def test_a_stored_caption_that_fails_the_rules_now_is_dropped_not_rendered(env):
    lead_id = _queueable(env)
    assert _upload(env, lead_id, caption="12,400 followers", finding=1).status_code == 200
    # the audit is edited so 12,400 is no longer a recorded number
    numbers = dict(_audit()["numbers"], followers=9000)
    _save_audit(env, lead_id, numbers=numbers)
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    html = env.rendered[-1]["html"]
    assert len(DATA_URI.findall(html)) == 1 and "12,400" not in html


def test_large_png_is_reencoded_and_the_total_is_capped(env, monkeypatch):
    lead_id = _queueable(env)
    noisy = Image.effect_noise((1600, 900), 90).convert("RGB")
    buf = BytesIO()
    noisy.save(buf, format="PNG")
    big = buf.getvalue()
    assert len(big) > 1_000_000
    assert _upload(env, lead_id, big, caption="The grid", finding=1).status_code == 200
    assert env.post(f"/api/outreach/leads/{lead_id}/queue").status_code == 200
    src = DATA_URI.findall(env.rendered[-1]["html"])[0]
    assert src.startswith("data:image/jpeg;base64,")
    with Image.open(io.BytesIO(base64.b64decode(src.split(",", 1)[1]))) as im:
        assert im.width == service.SHOT_MAX_WIDTH_PX

    store.update_lead(lead_id, status="ready")
    monkeypatch.setattr(service, "MAX_PDF_SHOT_BYTES", 1000)
    r = env.post(f"/api/outreach/leads/{lead_id}/queue")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "queue_blocked" and any("screenshot" in b.lower() for b in detail["blockers"])
    assert store.get_lead(lead_id)["status"] != "queued"


def test_day1_send_and_copy_never_carry_an_image():
    copy_src = open(os.path.join(ROOT, "outreach", "copy.py"), encoding="utf-8").read()
    runner_src = open(os.path.join(ROOT, "outreach", "runner.py"), encoding="utf-8").read()
    for word in ("screenshot", "<img", "data:image", "shots"):
        assert word not in copy_src
    send = next(l for l in runner_src.splitlines() if "sender.send_email(" in l)
    assert "image" not in send and "attach" not in send and "shot" not in send


async def test_a_real_pdf_renders_with_the_screenshot_inside():
    import pdfplumber
    issues = [dict(i) for i in test_social_pdf.ISSUES]
    issues[1]["shots"] = [_shot("The broken link in the bio", w=1400, h=900)]
    html = social_pdf.build_long_html(_long(issues, more_shots=[_shot("The grid on a phone", w=1080, h=2340)]))
    pdf = await reporting_report.render_pdf(html, margin_mm=social_pdf.LONG_MARGIN_MM)
    assert pdf[:4] == b"%PDF"
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        # The MMGA logo (cover and page corners, aspect about 1.75) is not a screenshot.
        images = sum(1 for p in doc.pages for im in p.images
                     if abs((im["srcsize"][0] / im["srcsize"][1]) - 650 / 372) > 0.02)
        text = " ".join((p.extract_text() or "") for p in doc.pages)
    assert images == 2
    assert "The broken link in the bio" in text and "MORE EVIDENCE" in text.upper()
