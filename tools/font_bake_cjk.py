#!/usr/bin/env python3
"""Bake a Chinese face into the packed-run tables the pen text engine falls back to.

The UI face is a proportional Latin font, and a MIDI title can be Chinese. Two
problems, and this file is both:

  * a Chinese glyph is a *picture*, not a few strokes: at 16 px it is about
    thirty horizontal runs, and there are four thousand of them in a common
    character set. Stored the way `Pte.*` is -- one list of x, y, length triples
    -- that is 450 KB of `project.json`, and Scratch's sharing limit is 5 MB
    for the whole project;
  * the text engine draws from `Pte.runs` with three `get`s a run, so the
    *drawing* is cheap and it is the *storage* that has to change.

So each glyph here is one packed string: every run is three characters, one
field each -- the x, the y and the length. The small faces use four, five or
six bits a field from the first 64 symbols; the 8x fallback uses seven bits
and all 128. The alphabet is chosen so Scratch's own comparison can read it:
`item # of` matches case-insensitively, so no symbol may appear twice in
either case -- uppercase, digits, punctuation and symbols that are not `"` or
`\\`.
A glyph is 90-120 characters instead of 450 bytes of JSON punctuation, and the
engine unpacks a glyph *once* (`pteCjkRuns`) into the same triple list the Latin
face uses -- so the drawing code is one path, not two.

    python3 tools/font_bake_cjk.py --font ~/chinese_mw.ttf --size 16
    python3 tools/font_bake_cjk.py --font ~/chinese_mw.ttf --size 104 --ui-size 24

**Eight times the size, then down.** The face is drawn at `size * 8` and scaled
back with Lanczos before it is cut into runs, which is what the Latin page face
was baked at (`Pte.px` 88 for an 11-pixel em) and the reason an English page
reads as text rather than as a stencil. At 4x a 12-pixel Chinese glyph keeps
only where two strokes cross and comes out as dashed fragments; at 8x the
strokes are solid, the average is a real pixel, and the result is the shape the
face meant.

What one em of the baked face *measures* is not decided here: `Cjk.em`,
`Cjk.min` and `Cjk.pen` live in `pte.inc.jsw` beside the Latin face's `Pte.em`,
because they are decisions about the page (how a Han character sits next to a
Latin capital) and not about the bitmap.

The characters are the 3,755 of GB2312 level 1 (the common simplified set) plus
kana and the CJK punctuation the UI face has no glyphs for. `chars` is written
**sorted by code point**, because the engine finds a character with a binary
search: a linear `indexOf` over four thousand entries, twenty times per title,
ten times a second, is most of a frame.

A face that may not be redistributed must not be baked: the table *is* the
font, in a form that cannot be un-baked.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

#: GB2312 level 1 (0xB0A1..0xD7F9): the 3,755 characters a common Chinese text
#: is made of. Level 2 is another 3,008 of rare names and technical words, and
#: at this size it costs more than the picture is worth.
L1_HI = range(0xB0, 0xD8)

#: The sixty-four symbols a packed run is written in. No two of them differ only
#: in case, because `item # of` in Scratch compares case-insensitively and would
#: read "a" and "A" as the same cell. `"` and `\` are left out: they are the two
#: characters a JSON string has to escape, and an escape per run is the third
#: character this packing just saved.
# 128 symbols: the 64 ASCII ones the small faces fit in, then 64 symbols
# that are neither letters nor digits (Scratch's `item # of` compares
# case-blind, so a case pair would be one entry) for the 7-bit face.
ALPHABET = ("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ!#$%&()*+,-./:;<=>?@[]^_{|}~"
            "¡¢£¤¥¦§¨©«¬®¯°±²³´¶·¸¹»¼½¾¿×÷"
            "∀∂∃∅∆∇∈∉∋∏∑−∗√∝∞∠∧∨∩∪∫∴∼≃≠≡≤≥⊂⊃⊄⊅⊆⊇")
KANA = "".join(chr(c) for c in range(0x3041, 0x3097)) + "".join(
    chr(c) for c in range(0x30A1, 0x30FB))
PUNCT = "，。！？、：；“”‘’（）《》【】…—·「」『』～"

#: What counts as "text this interface has to draw": the two CJK blocks a title
#: can be made of, the kana (a Japanese title is common in this corpus), and the
#: CJK punctuation the Latin face has no glyph for.
def CJK_RANGES(ch: str) -> bool:
    return ("\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff"
            or ch in PUNCT)


def gb2312_level1() -> str:
    out = []
    for hi in L1_HI:
        for lo in range(0xA1, 0xFF):
            try:
                ch = bytes([hi, lo]).decode("gb2312")
            except UnicodeDecodeError:
                continue
            if "\u4e00" <= ch <= "\u9fff":
                out.append(ch)
    return "".join(out)


def runs_of(image, threshold: int = 110) -> list[tuple[int, int, int]]:
    """One horizontal run per stretch of set pixels, row by row.

    The same shape `font_bake.py` uses, because the engine draws the unpacked
    result with the same loop.
    """
    width, height = image.size
    pixels = image.load()
    runs: list[tuple[int, int, int]] = []
    for y in range(height):
        x = 0
        while x < width:
            if pixels[x, y] >= threshold:
                start = x
                while x < width and pixels[x, y] >= threshold:
                    x += 1
                runs.append((start, y, x - start))
            else:
                x += 1
    return runs


def bake(font_path: Path, size: int, chars: str, out: Path, family: str,
         prefix: str = "Cjk",
         threshold: int = 110, supersample: int = 8) -> dict:
    from PIL import Image, ImageDraw, ImageFont

    face = ImageFont.truetype(str(font_path), size)
    ascent, descent = face.getmetrics()
    height = ascent + descent
    # One pixel of air on each side: a glyph with a left overhang must not be
    # clipped, and the runs keep the bearing the face gives them.
    widest = size + 6
    # Drawn eight times the size and scaled down before it is cut into runs --
    # the same oversampling the Latin page face was baked at. A Chinese
    # character at 12 pixels is a dozen hairlines: rendering it *at* 12 and
    # thresholding keeps only where two strokes cross, and the glyph comes out
    # as scattered dashes, which is exactly what the first bake did. At 4x the
    # strokes are solid; at 8x the average is a real pixel and the result is the
    # shape the face meant.
    ss = max(1, supersample)
    big = ImageFont.truetype(str(font_path), size * ss)

    packed: dict[str, str] = {}
    widths: dict[str, float] = {}
    for ch in chars:
        image = Image.new("L", (widest * ss, height * ss), 0)
        # Drawn at the top-left of its own ascent box: row 0 of the image is the
        # top of the line, and the baseline is `ascent` down. The engine puts the
        # box on the baseline with `Cjk.ascent`, exactly as it does for `Pte.*`.
        ImageDraw.Draw(image).text((ss, 0), ch, font=big, fill=255)
        image = image.resize((widest, height), Image.LANCZOS)
        runs = runs_of(image, threshold)
        if not runs:
            continue                       # a hole the face does not have
        for (x, y, length) in runs:
            if x >= len(ALPHABET) or y >= len(ALPHABET) or length >= len(ALPHABET):
                raise SystemExit(
                    f"{ch!r} needs more than {len(ALPHABET).bit_length() - 1} "
                    f"bits a field at {size} px: bake smaller, or teach the "
                    "engine a wider run")
        packed[ch] = "".join(ALPHABET[x] + ALPHABET[y] + ALPHABET[length]
                             for (x, y, length) in runs)
        widths[ch] = round((face.getlength(ch) or size) * 4) / 4

    ordered = sorted(packed)
    # **Five bits beats six.** A run is three fields, and at 16 pixels every one
    # of them is under 32 -- so two runs fit in five six-bit symbols (2 x 15 bits
    # against 5 x 6) where the wide form needs six. A fifth of the table back, and
    # the decoder pays two multiplies for it. A face whose runs are wider than 31
    # (a 32-pixel bake of a dense glyph is) keeps the six-bit form.
    top = 0
    for ch in ordered:
        s_ = packed[ch]
        for k in range(0, len(s_) - 2, 3):
            top = max(top, ALPHABET.index(s_[k]), ALPHABET.index(s_[k + 1]),
                      ALPHABET.index(s_[k + 2]))
    # **Four bits beats five** on a face small enough for it. At fourteen pixels
    # every field of a run is under 16, so a pair is twenty-four bits -- four
    # symbols, not five -- and the table loses another fifth. The engine reads the
    # width from `Cjk.bits`, so the forms sit in the same file and the decoder is
    # a branch, not a rewrite. A face baked eight times the size it is drawn has
    # fields past 63 and takes the seven-bit wide form.
    bits = 4 if top <= 15 else 5 if top <= 31 else 6 if top <= 63 else 7
    out.mkdir(parents=True, exist_ok=True)
    # The alphabet the packed runs are written in, once for both faces.
    (out / "Cjk.val.jsa").write_text(
        json.dumps(list(ALPHABET), separators=(",", ":")), encoding="utf-8")
    # `wid` is not written: every glyph in this face advances one em, so the
    # engine multiplies the face's own pixel size and the table is a constant
    # that does not need four thousand copies of itself in the project.
    #
    # `chars` is one *string*, not a list of 3,949 strings: a CJK character is
    # three bytes of UTF-8 and a list entry adds two quotes and a comma, so the
    # list cost 35 KB and the string costs 12. The engine reads it with
    # `letter of`, which is a native block, and a string index is an index.
    # `.jsv` is a *value*: the file's own text, no JSON quoting, no trailing
    # newline -- so the string costs exactly three bytes a glyph.
    (out / f"{prefix}.chars.jsv").write_text(
        "".join(ordered), encoding="utf-8")
    packed_list = [pack_runs(packed[ch], bits) for ch in ordered]
    (out / f"{prefix}.runs.jsa").write_text(
        json.dumps(packed_list, separators=(",", ":"), ensure_ascii=False),
        encoding="utf-8")
    return {"glyphs": len(ordered), "runs": sum(len(v) // 3 for v in packed.values()),
            "size": size, "ascent": ascent, "descent": descent, "bits": bits}


def pack_runs(wide: str, bits: int) -> str:
    """The six-bit run string, repacked -- two runs to five symbols where it fits.

    A run is `x, y, length`, each five bits at this size, so a pair is thirty bits
    and five six-bit symbols hold exactly thirty. The remainder of an odd run is
    written in the wide form and the decoder takes it as the last group. Bits 6
    and 7 also use the wide form: three symbols a run, one field each.
    """
    if bits == 4:
        out: list[str] = []
        n = len(wide) // 3
        for i in range(0, n - n % 2, 2):
            a = (ALPHABET.index(wide[i * 3]) * 256
                 + ALPHABET.index(wide[i * 3 + 1]) * 16
                 + ALPHABET.index(wide[i * 3 + 2]))
            b = (ALPHABET.index(wide[i * 3 + 3]) * 256
                 + ALPHABET.index(wide[i * 3 + 4]) * 16
                 + ALPHABET.index(wide[i * 3 + 5]))
            v = a * 4096 + b
            digits = []
            for _ in range(4):
                digits.append(ALPHABET[v % 64])
                v //= 64
            out.append("".join(reversed(digits)))
        if n % 2 == 1:
            out.append(wide[-3:])
        return "".join(out)
    if bits != 5:
        return wide
    out: list[str] = []
    n = len(wide) // 3
    for i in range(0, n - n % 2, 2):
        a = (ALPHABET.index(wide[i * 3]) * 1024
             + ALPHABET.index(wide[i * 3 + 1]) * 32
             + ALPHABET.index(wide[i * 3 + 2]))
        b = (ALPHABET.index(wide[i * 3 + 3]) * 1024
             + ALPHABET.index(wide[i * 3 + 4]) * 32
             + ALPHABET.index(wide[i * 3 + 5]))
        v = a * 32768 + b
        digits = []
        for _ in range(5):
            digits.append(ALPHABET[v % 64])
            v //= 64
        out.append("".join(reversed(digits)))
    if n % 2 == 1:
        out.append(wide[-3:])
    return "".join(out)


def ui_chars(source: Path) -> str:
    """Every Chinese character a *string literal* in the project carries.

    The interface is a known, finite set of text: the menus, the settings labels,
    the DAW's chips, the help pages. Those are the characters a reader looks at
    all day, so they are the ones worth baking at a size the pen can draw
    smoothly -- and the set is small enough (three hundred) that a face four
    times the resolution of the fallback costs less than a tenth of it.

    String literals only: a translator's Chinese sits in quotes, and the baked
    tables themselves are excluded so this cannot feed on its own output.
    """
    import re
    chars: set[str] = set()
    for path in sorted(source.rglob("*.jsw")):
        if path.name in ("cjk.tables.jsw", "pte.tables.jsw"):
            continue
        for literal in re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"',
                                  path.read_text(encoding="utf-8")):
            for ch in literal:
                if CJK_RANGES(ch):
                    chars.add(ch)
    return "".join(sorted(chars))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", required=True, type=Path,
                        help="the TrueType face to bake (must be licensed for redistribution)")
    parser.add_argument("--size", type=int, default=16,
                        help="pixel size to bake (default 16, which is the "
                             "interface's body size and the largest table the "
                             "five-megabyte limit holds: 18 px is another 50 KB "
                             "and 20 px another 150)")
    # `--em` is gone: what one em of this face measures is the *engine's*
    # number (`Cjk.em` in `pte.inc.jsw`), like the Latin face's `Pte.em`. A face
    # is a bitmap and a size; how an em of it sits beside an em of Latin is a
    # decision about the page.
    parser.add_argument("--out", default="userspace/np5/assets/lists", type=Path)
    parser.add_argument("--module", default=None, type=Path,
                        help="where the generated module goes (default: beside --out)")
    parser.add_argument("--chars", default="", help="extra characters, on top of GB2312-1")
    parser.add_argument("--threshold", type=int, default=110,
                        help="ink threshold, 0..255, applied after the downsample")
    parser.add_argument("--supersample", type=int, default=8,
                        help="draw at this multiple and scale down before "
                             "thresholding (default 8, the same oversampling the "
                             "Latin page face was baked at; below 3 a 12-pixel "
                             "Chinese glyph thresholds into fragments)")
    parser.add_argument("--family", default=None)
    parser.add_argument("--ui-size", type=int, default=32,
                        help="bake the interface's own ~300 characters again at "
                             "this size (default 32: a menu item is an em of about "
                             "eighteen pixels and a label one of twelve, so 32 is "
                             "the bake that is between one and two of the face's "
                             "own pixels per screen pixel -- the band where a "
                             "bitmap drawn by a pen still reads as a character)")
    parser.add_argument("--ui-source", default=Path("userspace/np5"), type=Path,
                        help="the tree whose string literals are the interface's "
                             "characters (default userspace/np5); '' to skip")
    args = parser.parse_args()

    chars = gb2312_level1() + KANA + PUNCT + args.chars
    family = args.family or args.font.stem
    big = bake(args.font, args.size, chars, args.out, family, "Cjk",
               args.threshold, args.supersample)
    ui = None
    if args.ui_size > 0 and args.ui_source:
        wanted = ui_chars(args.ui_source)
        if wanted:
            ui = bake(args.font, args.ui_size, wanted, args.out, family, "Ui",
                      args.threshold, args.supersample)
    module = "\n".join([
        "// Generated by tools/font_bake_cjk.py -- do not edit.",
        "//",
        f"// {family}, {big['size']} px for a title, "
        f"{ui['size'] if ui else 0} px for the interface,",
        f"// {big['glyphs']} glyphs in the fallback face"
        + (f" and {ui['glyphs']} in the interface one," if ui else ","),
        "// the CJK punctuation the UI face has no glyphs for. The licence of",
        "// the face travels with it; the baked table ships with the project.",
        "//",
        "// The numbers here are the *pixels*: how big each face was baked and where",
        "// its baseline sits. What one em of it measures, and the smallest em the",
        "// interface draws it at, are the engine's (`pte.inc.jsw`), because they",
        "// are about the page and not about the face.",
        "",
        f"public Cjk.n = {big['glyphs']};",
        f"public Cjk.px = {big['size']};",
        f"public Cjk.bits = {big['bits']};",
        f"public Cjk.ascent = {big['ascent']};",
        f"public Cjk.line = {big['ascent'] + big['descent']};",
        f"public Ui.n = {ui['glyphs'] if ui else 0};",
        f"public Ui.px = {ui['size'] if ui else 1};",
        f"public Ui.bits = {ui['bits'] if ui else 6};",
        f"public Ui.ascent = {ui['ascent'] if ui else 0};",
        f"public Ui.line = {(ui['ascent'] + ui['descent']) if ui else 1};",
        "",
    ])
    (args.module or (args.out.parent / "cjk.tables.jsw")).write_text(module, encoding="utf-8")
    print(f"  {family} at {big['size']} px: {big['glyphs']} glyphs, "
          f"{big['runs']} runs, ascent {big['ascent']} + descent {big['descent']}")
    if ui:
        print(f"  ... and {ui['glyphs']} of them again at {ui['size']} px: "
              f"{ui['runs']} runs")
    total = sum((args.out / name).stat().st_size
                for name in ("Cjk.chars.jsv", "Cjk.runs.jsa",
                             "Ui.chars.jsv", "Ui.runs.jsa")
                if (args.out / name).exists())
    print(f"  -> {args.out}/{{Cjk,Ui}}.* and "
          f"{args.module or (args.out.parent / 'cjk.tables.jsw')}  ({total / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
