"""Mark an audit screenshot before it is uploaded (Pillow only, no network).

Marks a screenshot in the MMGA style so the client PDF shows what each
finding points at: an orange (#f08a1c) box and arrows, an optional short
label chip (white text on MMGA blue), and, whenever there is a box, a lime
cursor and a "Marked by MMGA" pill at the box's lower right corner.

  python deploy/annotate_shot.py IN.png OUT.png --box x,y,w,h [--box ...]
      [--arrow x1,y1,x2,y2 ...] [--label "text" at x,y | --label "text" --at x,y]

Coordinates are pixels of the input image (x, y = top left; the arrow head is
drawn at x2,y2). IN and OUT must be PNG or JPEG files inside this repo's
data/ folder (checked on the real path, so ".." or a link cannot leave it),
and OUT may not be inside data/outreach_shots (stored screenshots are named
by their content; mark a copy, then upload it). Exit code 0 on success, 2 for
a usage or path problem.

The label is drawn into the picture, so the app's copy checker never reads
it. It therefore may not contain any digit (refused here, exit 2): a number
on a picture must come from the recorded numbers, and the caption (which is
copy checked) is the place for it.
"""
import argparse
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFont

RED = (0xF0, 0x8A, 0x1C)  # kept name: the mark colour (MMGA orange)
BLUE = (0x15, 0x42, 0xCC)
LIME = (0xD8, 0xF5, 0x64)
NAVY = (0x12, 0x25, 0x42)
PILL_TEXT = "Marked by MMGA"
WHITE = (255, 255, 255)
LINE = 5
MAX_LABEL_CHARS = 60
IMAGE_EXTS = (".png", ".jpg", ".jpeg")

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(_REPO, "data")
STORED_SHOTS_DIR = os.path.join(DATA_DIR, "outreach_shots")


def _fail(message: str):
    print(message, file=sys.stderr)
    sys.exit(2)


def _inside(path: str, root: str) -> bool:
    real, root = os.path.realpath(path), os.path.realpath(root)
    try:
        return os.path.commonpath([real, root]) == root
    except ValueError:  # another drive
        return False


def _check_path(path: str, *, output: bool) -> str:
    if not path.lower().endswith(IMAGE_EXTS):
        _fail(f"Refused: {path} must be a .png or .jpg file.")
    if not _inside(path, DATA_DIR):
        _fail(f"Refused: {path} is outside the data/ folder of this repo.")
    if output and _inside(path, STORED_SHOTS_DIR):
        _fail("Refused: do not write into data/outreach_shots; save the marked copy under data/weekly-prep/.")
    return os.path.realpath(path)


def _ints(text: str, count: int, what: str) -> list[int]:
    parts = [p.strip() for p in str(text).split(",")]
    if len(parts) != count:
        _fail(f"{what} needs {count} whole numbers separated by commas, got '{text}'.")
    try:
        return [int(p) for p in parts]
    except ValueError:
        _fail(f"{what} needs whole numbers, got '{text}'.")


def _font(size: int):
    for name in ("arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def draw_box(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int) -> None:
    if w <= 0 or h <= 0:
        _fail("A box needs a width and height above 0.")
    draw.rectangle([x, y, x + w, y + h], outline=RED, width=LINE)


def draw_arrow(draw: ImageDraw.ImageDraw, x1: int, y1: int, x2: int, y2: int) -> None:
    if (x1, y1) == (x2, y2):
        _fail("An arrow needs two different points.")
    draw.line([x1, y1, x2, y2], fill=RED, width=LINE)
    angle = math.atan2(y2 - y1, x2 - x1)
    size = LINE * 5
    left = (x2 - size * math.cos(angle - math.pi / 7), y2 - size * math.sin(angle - math.pi / 7))
    right = (x2 - size * math.cos(angle + math.pi / 7), y2 - size * math.sin(angle + math.pi / 7))
    draw.polygon([(x2, y2), left, right], fill=RED)


def draw_label(draw: ImageDraw.ImageDraw, text: str, x: int, y: int, image_height: int) -> None:
    font = _font(max(14, min(28, image_height // 30)))
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    pad = 6
    w, h = right - left + 2 * pad, bottom - top + 2 * pad
    draw.rounded_rectangle([x, y, x + w, y + h], radius=6, fill=BLUE)
    draw.text((x + pad - left, y + pad - top), text, fill=WHITE, font=font)


def draw_cursor(draw: ImageDraw.ImageDraw, x: int, y: int, size: int) -> None:
    """A lime pointer, navy outline, tip at x,y."""
    pts = [(0, 0), (0, 0.86), (0.2, 0.68), (0.34, 1.0), (0.5, 0.93), (0.36, 0.62), (0.62, 0.62)]
    draw.polygon([(x + px * size, y + py * size) for px, py in pts], fill=LIME, outline=NAVY, width=max(2, size // 14))


def draw_stamp(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], width: int, height: int) -> None:
    """The cursor and the "Marked by MMGA" pill at the box's lower right corner, kept inside the picture."""
    x, y, w, h = box
    font = _font(max(14, min(30, height // 26)))
    left, top, right, bottom = draw.textbbox((0, 0), PILL_TEXT, font=font)
    pad = max(8, (bottom - top) // 2)
    pw, ph = right - left + 2 * pad, bottom - top + 2 * pad
    px = min(max(4, x + w - pw), width - pw - 4)
    py = min(y + h + ph // 2, height - ph - 4)
    if py < y + h - ph:  # no room below the box: tuck it inside the lower edge
        py = max(4, y + h - ph - 8)
    draw.rounded_rectangle([px, py, px + pw, py + ph], radius=ph // 2, fill=BLUE, outline=LIME, width=3)
    draw.text((px + pad - left, py + pad - top), PILL_TEXT, fill=WHITE, font=font)
    size = ph
    cx = min(max(4, px - size // 3), width - size - 4)
    cy = max(4, py - size // 2)
    draw_cursor(draw, cx, cy, size)


def _label(values, at):
    """(text, (x, y)) from --label TEXT [at X,Y] and/or --at X,Y."""
    values = list(values or [])
    if len(values) >= 3 and values[-2].lower() == "at":
        at, values = values[-1], values[:-2]
    text = " ".join(values).strip()
    if not text:
        _fail("--label needs some text.")
    if len(text) > MAX_LABEL_CHARS:
        _fail(f"Keep the label short (at most {MAX_LABEL_CHARS} characters).")
    if any(ch.isdigit() for ch in text):
        # str.isdigit also catches other scripts' digits and superscripts.
        _fail("Refused: a label may not contain digits. The label is not copy checked, so put any "
              "recorded number in the caption instead and keep the label to words.")
    if not at:
        _fail('--label needs a position: --label "text" at x,y (or --at x,y).')
    return text, _ints(at, 2, "The label position")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Draw MMGA marks on an audit screenshot (inside data/ only).")
    p.add_argument("input")
    p.add_argument("output")
    p.add_argument("--box", action="append", default=[], help="x,y,w,h")
    p.add_argument("--arrow", action="append", default=[], help="x1,y1,x2,y2 (head at x2,y2)")
    p.add_argument("--label", nargs="+", default=None, help='"text" at x,y')
    p.add_argument("--at", default=None, help="x,y of the label's top left corner")
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    src = _check_path(args.input, output=False)
    out = _check_path(args.output, output=True)
    boxes = [_ints(b, 4, "--box") for b in args.box]
    arrows = [_ints(a, 4, "--arrow") for a in args.arrow]
    label = _label(args.label, args.at) if args.label is not None else None
    if not boxes and not arrows and not label:
        _fail("Nothing to draw: give at least one --box, --arrow or --label.")
    try:
        with Image.open(src) as im:
            im.load()
            fmt = im.format
            canvas = im.convert("RGB")
    except (OSError, ValueError) as e:
        _fail(f"Cannot read {args.input} as an image: {e}")
    draw = ImageDraw.Draw(canvas)
    for x, y, w, h in boxes:
        draw_box(draw, x, y, w, h)
    for x1, y1, x2, y2 in arrows:
        draw_arrow(draw, x1, y1, x2, y2)
    if boxes:
        draw_stamp(draw, tuple(boxes[-1]), canvas.width, canvas.height)
    if label:
        draw_label(draw, label[0], *label[1], image_height=canvas.height)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if out.lower().endswith(".png"):
        canvas.save(out, format="PNG", optimize=True)
    else:
        canvas.save(out, format="JPEG", quality=90)
    print(f"Marked {args.input}, saved as {args.output} ({fmt}, {canvas.width} x {canvas.height})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
