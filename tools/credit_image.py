"""Draw the player's credit line into a PNG, from the baked face itself.

The credit is two lines of text in the corner of the playing screen, and the pen
cannot afford it: the face is baked at 88 pixels and every glyph is a hundred-odd
horizontal runs, so ninety characters cost about seven thousand strokes a frame
-- three times the whole 3D scene (measured, `tools/np5_probe.js`). A costume is
drawn once by the renderer instead, so the credit is an image.

The image is made from `assets/lists/Pte.*.jsa`, the tables the pen draws from,
and not from a font file: the face is the author's own and the tables are the
only copy of it in the tree. That also means the picture and the pen text can
never drift -- the same runs, the same advances, the same case rule.

    python3 tools/credit_image.py            # rewrites assets/credit.png
    python3 tools/credit_image.py --check    # says what it would write

The case markers are the page engine's: `^` keeps a word in capitals and `~`
forces the next letter lowercase (see pte.inc.jsw).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ModuleNotFoundError:  # pragma: no cover - the message is the point
    raise SystemExit(
        "credit_image.py needs Pillow (pip install pillow); "
        "`tools/font_bake.py` needs the same package"
    )

ROOT = Path(__file__).resolve().parent.parent
LISTS = ROOT / "userspace/np5/assets/lists"
OUT = ROOT / "userspace/np5/assets/credit.png"

# The two lines, in draw order. The middle dots are the face's own separator.
LINES = [
    "(C) 2025 lqx211  \u00b7  All Rights ^Reserved",
    "Bilibili ^UID 3546654972053873  \u00b7  Git^H~ub @~lqx211  \u00b7  Scratch @~kthreadd",
]
# The settings page's hint grey, a shade lighter: this one sits on the picture
# rather than on a page's paper, and a credit nobody can read is not a credit.
INK = (0x5A, 0x70, 0x86)

# From `pte.tables.jsw`: the baked size, its em, and the line's own height.
PX = 88
EM = 11
LINE = 112
ASCENT = 89


def load(name: str) -> list:
    return json.loads((LISTS / f"Pte.{name}.jsa").read_text())


CHARS = load("chars")
START = load("start")
RUNS = load("runs")
WID = load("wid")


def cells(text: str) -> list[tuple[int, float]]:
    """The glyph cell of each character and the advance before it.

    The same rule `pteGlyph` applies: `item # of` is case-blind here as it is in
    Scratch, so a letter is drawn lowercase unless it begins a word, and the
    markers say otherwise.
    """
    out: list[tuple[int, float]] = []
    at_word = True
    caps = False
    low = False
    for ch in text:
        if ch == "^":
            caps = True
            continue
        if ch == "~":
            low = True
            continue
        try:
            cell = CHARS.index(ch) + 1
        except ValueError:
            out.append((0, 4.0))
            at_word, caps, low = True, False, False
            continue
        if 34 <= cell <= 59:
            if low or (not at_word and not caps):
                cell += 32
            at_word, low = False, False
        else:
            at_word, caps, low = True, False, False
        out.append((cell, float(WID[cell - 1])))
    return out


def draw(pen: ImageDraw.ImageDraw, text: str, x: float, y: float, scale: float) -> float:
    """One line of ink from `x`, its box top at `y`; returns the width drawn.

    The runs are measured down from the top of the face's box, which is the same
    direction an image's y goes -- so a run's row is added, not subtracted.
    """
    for cell, adv in cells(text):
        if cell:
            # `Pte.start` is 1-based into `Pte.runs`, the same way the pen reads
            # it; a Python list is not, hence the -1 at both ends.
            for a in range(START[cell - 1] - 1, START[cell] - 1, 3):
                ax, ay, w = RUNS[a], RUNS[a + 1], RUNS[a + 2]
                x0 = x + ax * scale
                top = y + ay * scale
                pen.rectangle(
                    [x0, top, max(x0 + 1, x + (ax + w) * scale), top + scale],
                    fill=INK,
                )
        x += adv * scale
    return x


def build(em: float, res: float, ss: int) -> tuple[Image.Image, float, float]:
    """The image, and its size in stage pixels.

    Drawn at `ss` image pixels per baked pixel and then reduced: the face is baked
    at 88 pixels and shown at eight, so at the size the credit wants a run is a
    fifth of a pixel wide and rectangles that thin are not text. The pen draws the
    same glyphs from the same runs, so a supersampled reduction is the honest
    version of what the page does at a size where it cannot show its own detail.
    """
    width = max(sum(adv for _, adv in cells(line)) for line in LINES) + PX
    inner = Image.new("RGBA", (int(width * ss), int(LINE * len(LINES) * ss)), (0, 0, 0, 0))
    pen = ImageDraw.Draw(inner)
    for i, line in enumerate(LINES):
        draw(pen, line, 0, i * LINE * ss, ss)
    box = inner.getbbox()
    if box:
        inner = inner.crop(box)
    # One baked pixel is `ss` of the inner image's pixels, so this puts the face's
    # own em (PX baked pixels) at `em` stage pixels drawn at `res` each.
    scale = em * res / (PX * ss)
    image = inner.resize(
        (max(1, round(inner.width * scale)), max(1, round(inner.height * scale))),
        Image.LANCZOS,
    )
    return image, image.width / res, image.height / res


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--em", type=float, default=8.14,
                        help="the face's size on screen, in stage pixels (0.74 em of an 11 px face)")
    parser.add_argument("--res", type=float, default=2,
                        help="image pixels per stage pixel; the costume's bitmapResolution")
    parser.add_argument("--ss", type=int, default=8,
                        help="image pixels per baked pixel before the reduction")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--check", action="store_true", help="say what would be written")
    args = parser.parse_args()

    image, w, h = build(args.em, args.res, args.ss)
    print(f"{args.out.relative_to(ROOT)}: {image.width}x{image.height} px, "
          f"{w:.1f}x{h:.1f} stage px at res={args.res:g} "
          f"(centerx=0 centery={h / 2:.1f})")
    if args.check:
        return
    args.out.parent.mkdir(parents=True, exist_ok=True)
    image.save(args.out)


if __name__ == "__main__":
    main()
