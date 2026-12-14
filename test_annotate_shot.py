"""deploy/annotate_shot.py: red boxes, arrows and a label chip on an audit
screenshot, confined to the repo's data/ folder, no network."""
import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent
RED = (0xF0, 0x8A, 0x1C)
BLUE = (0x15, 0x42, 0xCC)


def _mod():
    spec = importlib.util.spec_from_file_location("annotate_shot", ROOT / "deploy" / "annotate_shot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def work():
    folder = ROOT / "data" / "weekly-prep" / "work" / f"test-annotate-{uuid.uuid4().hex[:8]}"
    folder.mkdir(parents=True)
    yield folder
    for p in folder.iterdir():
        p.unlink()
    folder.rmdir()


def _white(path: Path, size=(400, 300)):
    Image.new("RGB", size, (255, 255, 255)).save(path)


def _close(a, b, tol=12):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def test_box_arrow_and_label_draw_red_pixels(work):
    src, out = work / "in.png", work / "out.png"
    _white(src)
    rc = _mod().main([str(src), str(out), "--box", "50,40,120,80", "--arrow", "300,250,200,150",
                      "--label", "Bio link", "--at", "60,200"])
    assert rc == 0
    with Image.open(out) as im:
        im = im.convert("RGB")
        assert _close(im.getpixel((50, 80)), RED)        # left edge of the box
        assert _close(im.getpixel((110, 41)), RED)       # top edge
        assert _close(im.getpixel((110, 80)), (255, 255, 255))  # inside stays clear
        assert _close(im.getpixel((250, 200)), RED)      # on the arrow shaft
        chip = [im.getpixel((x, y)) for x in range(60, 120) for y in range(200, 220)]
        assert any(_close(p, BLUE) for p in chip) and any(_close(p, (255, 255, 255), 40) for p in chip)
    assert src.read_bytes() != out.read_bytes()


def test_label_also_takes_the_at_word_form(work):
    src, out = work / "in.png", work / "out.png"
    _white(src)
    assert _mod().main([str(src), str(out), "--label", "Contact line", "at", "20,20"]) == 0
    with Image.open(out) as im:
        assert any(_close(im.convert("RGB").getpixel((x, 25)), BLUE) for x in range(20, 60))


def test_refuses_paths_outside_data(work, tmp_path):
    mod = _mod()
    outside = tmp_path / "in.png"
    _white(outside)
    with pytest.raises(SystemExit):
        mod.main([str(outside), str(work / "out.png"), "--box", "1,1,5,5"])
    src = work / "in.png"
    _white(src)
    for bad_out in (tmp_path / "out.png", ROOT / "data" / ".." / "config.png",
                    ROOT / "data" / "outreach_shots" / "x.png", work / "out.db"):
        with pytest.raises(SystemExit):
            mod.main([str(src), str(bad_out), "--box", "1,1,5,5"])
        assert not Path(bad_out).exists()


def test_bad_geometry_and_nothing_to_draw_are_refused(work):
    mod = _mod()
    src = work / "in.png"
    _white(src)
    for args in (["--box", "1,2,3"], ["--box", "a,b,c,d"], ["--arrow", "1,2,3"], [],
                 ["--label", "x" * 61, "--at", "1,1"], ["--label", "hi"]):
        with pytest.raises(SystemExit):
            mod.main([str(src), str(work / "o.png"), *args])


def test_helper_makes_no_network_calls():
    text = (ROOT / "deploy" / "annotate_shot.py").read_text(encoding="utf-8")
    for word in ("urllib", "requests", "http", "socket", "subprocess"):
        assert word not in text


def test_label_with_digits_is_refused_because_it_is_not_copy_checked(work):
    mod = _mod()
    src = work / "in.png"
    _white(src)
    for text in ("35 days quiet", "3x reach", "Posts in 2025", "Only ٣ posts", "Top²"):
        with pytest.raises(SystemExit) as e:
            mod.main([str(src), str(work / "o.png"), "--label", text, "--at", "1,1"])
        assert e.value.code == 2, text
    assert not (work / "o.png").exists()
    assert mod.main([str(src), str(work / "o.png"), "--label", "Long posting gap", "--at", "1,1"]) == 0
    prompt = (ROOT / "deploy" / "weekly-outreach-prompt.md").read_text(encoding="utf-8")
    assert "no digits" in prompt


def test_a_box_gets_the_cursor_and_the_marked_by_mmga_pill(work):
    src, out = work / "in.png", work / "out.png"
    _white(src)
    assert _mod().main([str(src), str(out), "--box", "40,40,120,80"]) == 0
    with Image.open(out) as im:
        px = im.convert("RGB")
        blues = sum(1 for x in range(0, px.width) for y in range(0, px.height) if _close(px.getpixel((x, y)), BLUE, 6))
        limes = sum(1 for x in range(0, px.width) for y in range(0, px.height) if _close(px.getpixel((x, y)), (0xD8, 0xF5, 0x64), 6))
    assert blues > 200 and limes > 20      # the blue pill and the lime cursor / pill outline
