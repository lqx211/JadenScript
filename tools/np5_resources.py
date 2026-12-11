#!/usr/bin/env python3
"""Move NotePlayer's large tables out of project.json and into PNG costumes.

The shipped project is at 5,000,000 bytes of `project.json`; the baked song's
event columns and the 8x Chinese fallback are most of the remaining state. They
do not have to be *lists* at rest: a 478 x 318 inset in a 480 x 360 RGBA costume
holds 19,000 bytes, and Scratch counts a costume against the 10 MB asset limit,
not the 5 MB JSON limit. The top 40 rows are transparent: the loading text is
pen strokes, and the pen layer is behind every sprite, so the bitmap has to
leave a hole for it.

The song tables are read at the first green flag. The Chinese fallback is last
in the same stream and is read only when `Set.lang` becomes 1, so a reader who
never chooses Chinese never pays its 2.4 MB scan. A 480 x 360 stage shows the
progress in variable monitors; a 640 x 480 one draws it on the pen layer.

The price is read time. `touching color?` is one query per bit, so the song
tables cost a scan at the first green flag and the Chinese fallback costs
another only when Chinese is chosen, each with a progress screen. The debug
build keeps the plain `.jsa` imports and skips the loader; the release build is
made from a copy whose imports are removed, so only the release pays it.

    python3 tools/np5_resources.py generate
    python3 tools/np5_resources.py release-src --out build/np5-release-src
"""

from __future__ import annotations

import argparse
import ast
import json
import shutil
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bmp_pack  # noqa: E402
import font_bake_cjk  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NP5 = ROOT / "userspace" / "np5"
COLS, ROWS = 478, 318
# The top of the costume is a transparent band for the pen text: the storage
# costume is a sprite, and the pen layer is behind every sprite. The data grid
# starts below the text so the two never overlap.
TOP_BAND = 40
CAP = bmp_pack.grid_capacity(COLS, ROWS)       # 19,000 bytes a costume
RAW = ROOT / "build" / "np5-resource.bin"

# (target, file, kind, width, signed, scale, label)
# kind 0 = big-endian integer, 1 = two-byte length + ASCII bytes.
# `target` is the branch in `addValue` / `addText` in the generated reader.
TABLES = [
    (2,  "song/Player.EvTick.jsa",      0, 2, 0, 1,   "event ticks"),
    (3,  "song/Player.EvA.jsa",         0, 2, 1, 2,   "event data A"),
    (4,  "song/Player.EvB.jsa",         0, 1, 0, 1,   "event data B"),
    (5,  "song/Player.EvChan.jsa",      0, 1, 1, 1,   "event channels"),
    (6,  "song/Player.EvKind.jsa",      0, 1, 0, 1,   "event kinds"),
    (7,  "song/Player.EvLen.jsa",       0, 1, 0, 1,   "event lengths"),
    (8,  "song/Player.EvSemis.jsa",     0, 2, 1, 100, "event semitones"),
    (9,  "song/Player.EvSlot.jsa",      0, 2, 0, 1,   "event slots"),
    (10, "song/Player.EvSprite.jsa",    0, 1, 0, 1,   "event sprites"),
    (11, "song/Player.EvTrk.jsa",       0, 1, 0, 1,   "event tracks"),
    (12, "song/Player.EvVoice.jsa",     0, 1, 1, 1,   "event voices"),
    (13, "song/Player.EvIndex.jsa",     0, 2, 0, 1,   "tick index"),
    (14, "song/Note.tick.jsa",          0, 2, 0, 1,   "note ticks"),
    (15, "song/Note.key.jsa",           0, 1, 0, 1,   "note keys"),
    (16, "song/Note.len.jsa",           0, 1, 0, 1,   "note lengths"),
    (17, "song/Note.trk.jsa",           0, 1, 0, 1,   "note tracks"),
    (18, "song/Song.LyricText.jsa",     1, 1, 0, 1,   "lyric words"),
    (19, "song/Song.LyricTick.jsa",     0, 2, 0, 1,   "lyric ticks"),
    # Last: the song tables are read at the first green flag, the Chinese
    # fallback only when the reader chooses Chinese.
    (1,  "assets/lists/Cjk.runs.8x.jsa", 1, 1, 0, 1,  "CJK fallback"),
]


def values(rel: str) -> list:
    return ast.literal_eval((NP5 / rel).read_text(encoding="utf-8"))


def encode_int(v: float, width: int, signed: int, scale: int) -> bytes:
    n = int(round(float(v) * scale))
    if signed:
        return int(n).to_bytes(width, "big", signed=True)
    return int(n).to_bytes(width, "big", signed=False)


def build_stream() -> tuple[bytes, list[dict]]:
    out = bytearray()
    plan = []
    for target, rel, kind, width, signed, scale, label in TABLES:
        data = values(rel)
        start = len(out)
        if kind == 0:
            for v in data:
                out.extend(encode_int(v, width, signed, scale))
        else:
            for item in data:
                text = str(item)
                if target == 1:
                    # The 8x fallback is packed in the 128-symbol alphabet,
                    # which is not all ASCII. Store the alphabet index instead;
                    # the JSW reader maps it back through `Cjk.val`.
                    raw = bytes(font_bake_cjk.ALPHABET.index(ch) for ch in text)
                else:
                    raw = text.encode("ascii")
                out.extend(struct.pack(">H", len(raw)))
                out.extend(raw)
        plan.append({
            "target": target, "kind": kind, "width": width, "signed": signed,
            "scale": scale, "count": len(data), "offset": start,
            "bytes": len(out) - start, "label": label, "file": rel,
            "list": list_var(target),
        })
    return bytes(out), plan


def alpha_pixel_png(path: Path) -> None:
    """A 2 x 2 RGBA costume with one opaque pixel and three clear ones."""
    rows = bytearray()
    for y in range(2):
        rows.append(0)
        for x in range(2):
            rows.extend(bytes([255, 255, 255, 255]) if (x, y) == (0, 0)
                        else bytes([0, 0, 0, 0]))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return (len(body).to_bytes(4, "big") + tag + body
                + zlib.crc32(tag + body).to_bytes(4, "big"))

    ihdr = (2).to_bytes(4, "big") + (2).to_bytes(4, "big") + bytes([8, 6, 0, 0, 0])
    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", ihdr)
                     + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
                     + chunk(b"IEND", b""))


def generate() -> tuple[bytes, list[dict]]:
    stream, plan = build_stream()
    assets = NP5 / "assets" / "resources"
    assets.mkdir(parents=True, exist_ok=True)
    # Remove old chunks so a shorter stream does not leave a stale costume.
    for old in assets.glob("chunk*.png"):
        old.unlink()
    chunks = (len(stream) + CAP - 1) // CAP
    for n in range(chunks):
        piece = stream[n * CAP:(n + 1) * CAP]
        bits = bmp_pack.grid_bits(piece, left=1, top=TOP_BAND, cols=COLS, rows=ROWS)
        bmp_pack.write_png_at(assets / f"chunk{n + 1}.png", bmp_pack.W, bmp_pack.H,
                              bits, band=TOP_BAND)
    alpha_pixel_png(assets / "pixel.png")
    RAW.parent.mkdir(parents=True, exist_ok=True)
    RAW.write_bytes(stream)
    (assets / "manifest.json").write_text(json.dumps({
        "bytes": len(stream), "chunks": chunks, "capacity": CAP,
        "cols": COLS, "rows": ROWS, "band": TOP_BAND, "tables": plan,
    }, indent=2) + "\n", encoding="utf-8")
    write_jsw(plan, len(stream), chunks)
    patch_main()
    print(f"resources: {len(stream):,} bytes -> {chunks} chunk(s) of {CAP} -> {assets}")
    return stream, plan


def patch_main() -> None:
    """The handful of Stage variables and the include the loader needs.

    The generated `resources.jsw` owns the read-only plan numbers; the debug
    source owns the switches, because `release-src` flips `resLazy` there.
    """
    path = NP5 / "main.jsw"
    text = path.read_text(encoding="utf-8")
    marker = "public Load.trackPri = [];         // tracks -> 1 when it is a line\n"
    if "public Load.resLazy" not in text:
        if marker not in text:
            raise SystemExit("main.jsw: Load.trackPri marker not found")
        text = text.replace(marker, marker + """
// ---- lazy resource load ----
// The debug build keeps the plain `.jsa` imports and every script below sees
// `resLazy` 0, so the resource sprite returns at once and nothing changes.
// The release source has no imports: `resLazy` is 1, the reader walks the
// chunk costumes, and only then does the menu or the picture appear.
public Load.resLazy = 0;
public Load.resLoaded = 0;          // survives a green flag; a reload starts 0
public Load.resources = 0;          // 1 read, 2 screen cleared
public Load.resRead = 0;            // bytes read, for the progress line
public Load.pos = 0;                // bit offset in the current chunk
public Load.chunk = 1;
public Load.chunkShown = 0;
public Load.screen = 0;             // 1 when the stage can hold the pen screen
public Load.line1 = "Unpacking resources";
public Load.line2 = "";
// monitor Stage.Load.line1 large at 10,10 460x40 hidden
// monitor Stage.Load.line2 large at 10,55 460x70 hidden
""")
    if "public Load.cjkLoaded" not in text:
        marker = "public Load.resLazy = 0;\n"
        if marker not in text:
            raise SystemExit("main.jsw: resLazy marker not found")
        text = text.replace(marker, marker +
            "public Load.cjkLoaded = 0;          // the Chinese fallback has been read\n"
            "public Load.cjkLoading = 0;         // 1 while the fallback scan is running\n")
    if 'include "resources.jsw"' not in text:
        marker = 'include "loader.jsw"\n'
        if marker not in text:
            raise SystemExit("main.jsw: loader include marker not found")
        text = text.replace(marker, marker + 'include "resources.jsw"\n')
    path.write_text(text, encoding="utf-8")


def write_jsw(plan: list[dict], total: int, chunks: int) -> None:
    cjk = plan[-1]
    if cjk["target"] != 1:
        raise SystemExit("write_jsw: the CJK table must be last")
    core = cjk["offset"]
    cjk_offset = cjk["offset"]
    cjk_bytes = cjk["bytes"]
    cjk_tab = len(plan)

    def arr(field: str) -> str:
        return "[" + ", ".join(str(p[field]) for p in plan) + "]"

    imports = "\n".join(
        f'    import "assets/resources/chunk{n + 1}.png" as "chunk{n + 1}";'
        f' // costume centerx=240 centery=180 res=1'
        for n in range(chunks)
    )
    branches = "\n".join(
        f'        if (n == {n + 1}) {{\n'
        f'            Looks.switchCostume("chunk{n + 1}");\n'
        f'        }}' if n == 0 else
        f'        elif (n == {n + 1}) {{\n'
        f'            Looks.switchCostume("chunk{n + 1}");\n'
        f'        }}'
        for n in range(chunks)
    )
    names = "[" + ", ".join(json.dumps(p["label"]) for p in plan) + "]"
    ints = [p for p in plan if p["kind"] == 0]
    texts = [p for p in plan if p["kind"] == 1]
    targets = "\n".join(
        f'        {"if" if i == 0 else "elif"} (target == {p["target"]}) '
        f'{{ {list_var(p["target"])}.add(v); }}'
        for i, p in enumerate(ints)
    )
    text_targets = "\n".join(
        f'        {"if" if i == 0 else "elif"} (target == {p["target"]}) '
        f'{{ {list_var(p["target"])}.add(s); }}'
        for i, p in enumerate(texts)
    )
    clears = "\n".join(f"        {list_var(p['target'])}.clear();" for p in plan)
    jsw = f"""// Generated by tools/np5_resources.py -- do not edit.
//
// {total:,} bytes of the baked song's event columns and the 8x CJK fallback,
// carried in {chunks} bit-per-pixel costumes. The song is read at the first
// green flag; the Chinese fallback is last and is read only when `Set.lang`
// becomes 1. `Load.resLazy` is 1 only in the release source.
public Load.resTotal = {total};
public Load.resChunks = {chunks};
public Load.resCap = {CAP};
public Load.resCols = {COLS};
public Load.resRows = {ROWS};
public Load.resEvents = {next(p['count'] for p in plan if p['target'] == 2)};
public Load.resCore = {core};
public Load.resCjkOffset = {cjk_offset};
public Load.resCjkBytes = {cjk_bytes};
public Load.resCjkTab = {cjk_tab};

resource: name="resource", x=0, y=0, size=100, direction=90, show=0, costume=1, volume=100, layer=1, rotation="all", draggable=0;
class resource {{
{imports}
    private _shown;
    private _cjkon;

    private void showChunk(n) {{
{branches}
    }}

    metadata greenFlag pos 0,0;
    public void greenFlag() {{
        if (Load.resLazy == 0) {{
            Load.resources = 2;
            return;
        }}
        if (Load.cjkLoaded == 0) {{
            Load.cjkLoading = 0;
        }}
        if (Load.resLoaded == 0) {{
            Load.resources = 0;
            Load.chunk = 1;
            Load.chunkShown = 0;
            while (Screen.measured == 0) {{
                Control.wait(0);
            }}
            Load.screen = 0;
            if (Screen.w >= 640 && Screen.h >= 480) {{
                Load.screen = 1;
            }}
            Load.line1 = "Unpacking resources";
            Load.line2 = "Loading Example MIDI file - 0%";
            if (Load.screen == 0) {{
                Variables.showVariable(Load.line1);
                Variables.showVariable(Load.line2);
            }}
            Looks.show();
            _shown = 0;
            showChunk(1);
            _shown = 1;
            Load.chunkShown = 1;
            Control.broadcast("resScan");
            while (Load.resources == 0) {{
                if (Load.chunk <= Load.resChunks && Load.chunk != _shown) {{
                    showChunk(Load.chunk);
                    _shown = Load.chunk;
                    Load.chunkShown = _shown;
                }}
                Control.wait(0);
            }}
            Looks.hide();
            if (Load.screen == 0) {{
                Variables.hideVariable(Load.line1);
                Variables.hideVariable(Load.line2);
            }}
            Load.resLoaded = 1;
            Load.resources = 2;
        }} else {{
            Load.resources = 2;
        }}
        // The Chinese fallback is last in the stream and is walked when the
        // reader has chosen Chinese *or* the loaded song's title needs it (see
        // `Load.cjkWanted` at the end of `resScan`). The watch is what makes
        // those two decisions, plus the language page, the only trigger.
        _cjkon = 0;
        while (1) {{
            if ((Set.lang == 1 || Load.cjkWanted == 1) && Load.cjkLoaded == 0
                && Load.cjkLoading == 0 && Load.resLoaded == 1) {{
                Load.cjkLoading = 1;
                Control.broadcast("resCjk");
            }}
            if (Load.cjkLoading == 1) {{
                if (_cjkon == 0) {{
                    Looks.show();
                    _cjkon = 1;
                    Variables.showVariable(Load.line1);
                    Variables.showVariable(Load.line2);
                }}
                if (Load.chunk <= Load.resChunks && Load.chunk != _shown) {{
                    showChunk(Load.chunk);
                    _shown = Load.chunk;
                }}
                Load.chunkShown = _shown;
            }} elif (_cjkon == 1) {{
                Looks.hide();
                Variables.hideVariable(Load.line1);
                Variables.hideVariable(Load.line2);
                _cjkon = 0;
            }}
            Control.wait(0);
        }}
    }}
}}

reader: name="reader", x=0, y=0, size=100, direction=90, show=0, costume=1, volume=100, layer=2, rotation="all", draggable=0;
class reader {{
    import "assets/resources/pixel.png" as "pixel"; // costume centerx=1 centery=1 res=2

    private resKind = {arr("kind")};
    private resWidth = {arr("width")};
    private resCount = {arr("count")};
    private resTarget = {arr("target")};
    private resSigned = {arr("signed")};
    private resScale = {arr("scale")};
    private resName = {names};

    private _rB;
    private _rBits;
    private _rK;
    private _rN;
    private _rS;
    private _rI;
    private _rTab;
    private _rKind;
    private _rWidth;
    private _rCount;
    private _rTarget;
    private _rSigned;
    private _rScale;
    private _rV;
    private _rCh;
    private _rX;
    private _rY;
    private _rLast;
    private _rValues;

    private void addValue(target, v) {{
{targets}
    }}

    private void addText(target, s) {{
{text_targets}
    }}

    private void charOf(v) {{
        _rCh = " ";
        if (v >= 32 && v <= 126) {{
            _rCh = Char.text.get(v - 31);
        }}
    }}

    private void progress() {{
        if (Load.cjkLoading == 1) {{
            Load.line2 = f"Loading Chinese font - {{Operators.round(Load.resRead * 100 / Load.resTotal)}}%";
        }} else {{
            Load.line2 = f"Loading Example MIDI file - {{resName.get(_rTab)}} {{Operators.round(Load.resRead * 100 / Load.resTotal)}}%";
        }}
    }}

    private void readByte() {{
        _rB = 0;
        _rBits = 0;
        while (_rBits < 8) {{
            _rX = (Load.pos % Load.resCols) - 238;
            _rY = {179 - TOP_BAND} - Operators.math("floor", Load.pos / Load.resCols);
            Motion.setXY(_rX, _rY);
            _rB *= 2;
            if (Sensing.touchingColor("#000000")) {{
                _rB += 1;
            }}
            Load.pos += 1;
            if (Load.pos >= Load.resCap * 8) {{
                Load.pos = 0;
                if (Load.chunk < Load.resChunks) {{
                    Load.chunk += 1;
                    while (Load.chunkShown != Load.chunk) {{
                        Control.wait(0);
                    }}
                }}
            }}
            _rBits += 1;
        }}
        Load.resRead += 1;
        _rCh = _rB;
    }}

    metadata resScan pos 0,0;
    public void resScan() {{ // hook: broadcast resScan
        Looks.hide();
{clears}
        Cjk.of.clear();
        Cjk.len.clear();
        Cjk.run.clear();
        Cjk.end = 0;
        Load.pos = 0;
        Load.resRead = 0;
        Load.resTotal = {core};
        Load.chunk = 1;
        Load.chunkShown = 0;
        _rLast = 0;
        _rValues = 0;
        _rTab = 1;
        while (_rTab < {cjk_tab}) {{
            _rKind = resKind.get(_rTab);
            _rWidth = resWidth.get(_rTab);
            _rCount = resCount.get(_rTab);
            _rTarget = resTarget.get(_rTab);
            _rSigned = resSigned.get(_rTab);
            _rScale = resScale.get(_rTab);
            _rI = 0;
            while (_rI < _rCount) {{
                if (_rKind == 0) {{
                    _rV = 0;
                    _rK = 0;
                    while (_rK < _rWidth) {{
                        readByte();
                        _rV = _rV * 256 + _rCh;
                        _rK += 1;
                    }}
                    if (_rSigned == 1) {{
                        if (_rWidth == 1 && _rV >= 128) {{
                            _rV -= 256;
                        }}
                        if (_rWidth == 2 && _rV >= 32768) {{
                            _rV -= 65536;
                        }}
                    }}
                    if (_rScale != 1) {{
                        _rV = _rV / _rScale;
                    }}
                    addValue(_rTarget, _rV);
                }} else {{
                    readByte();
                    _rN = _rCh * 256;
                    readByte();
                    _rN += _rCh;
                    _rS = "";
                    _rK = 0;
                    while (_rK < _rN) {{
                        readByte();
                        charOf(_rCh);
                        _rS = join(_rS, _rCh);
                        _rK += 1;
                    }}
                    addText(_rTarget, _rS);
                }}
                _rI += 1;
                _rValues += 1;
                if (_rValues % 256 == 0) {{
                    if (Sensing.timer() - _rLast >= 0.5) {{
                        progress();
                        Control.wait(0);
                        _rLast = Sensing.timer();
                    }}
                }}
            }}
            progress();
            Control.wait(0);
            _rTab += 1;
        }}
        Load.resources = 1;
        // A Chinese *title* needs the fallback face even when the interface is
        // English: the title is data, and the interface's own glyphs do not
        // cover it -- it drew as a row of the boxes that mean "no glyph". The
        // scan is one pass over the title, once, against a face that takes
        // twenty seconds to read.
        Load.cjkWanted = 0;
        _rI = 1;
        while (_rI <= Operators.length(Song.title)) {{
            // The case markers are not characters of the title (`|T|V动画`).
            _rCh = Operators.letterOf(_rI, Song.title);
            _rK = 0;
            if (_rCh == "|" || _rCh == "^" || _rCh == "#" || _rCh == "~") {{
                _rK = 1;
            }}
            if (_rK == 0 && Pte.chars.indexOf(_rCh) == 0) {{
                Load.cjkWanted = 1;
                _rI = Operators.length(Song.title);
            }}
            _rI += 1;
        }}
    }}

    metadata resCjk pos 0,0;
    public void resCjk() {{ // hook: broadcast resCjk
        Looks.hide();
        Cjk.runs.clear();
        Cjk.of.clear();
        Cjk.len.clear();
        Cjk.run.clear();
        Cjk.end = 0;
        Load.resTotal = {cjk_bytes};
        Load.resRead = 0;
        Load.pos = ({cjk_offset} % Load.resCap) * 8;
        Load.chunk = Operators.math("floor", {cjk_offset} / Load.resCap) + 1;
        Load.chunkShown = 0;
        Load.line1 = "Loading Chinese font";
        Load.line2 = "Loading Chinese font - 0%";
        while (Load.chunkShown != Load.chunk) {{
            Control.wait(0);
        }}
        _rLast = 0;
        _rValues = 0;
        _rTab = {cjk_tab};
        _rKind = resKind.get(_rTab);
        _rWidth = resWidth.get(_rTab);
        _rCount = resCount.get(_rTab);
        _rTarget = resTarget.get(_rTab);
        _rSigned = resSigned.get(_rTab);
        _rScale = resScale.get(_rTab);
        _rI = 0;
        while (_rI < _rCount) {{
            readByte();
            _rN = _rCh * 256;
            readByte();
            _rN += _rCh;
            _rS = "";
            _rK = 0;
            while (_rK < _rN) {{
                readByte();
                _rCh = Cjk.val.get(_rCh + 1);
                _rS = join(_rS, _rCh);
                _rK += 1;
            }}
            addText(_rTarget, _rS);
            _rI += 1;
            _rValues += 1;
            if (_rValues % 256 == 0) {{
                if (Sensing.timer() - _rLast >= 0.5) {{
                    progress();
                    Control.wait(0);
                    _rLast = Sensing.timer();
                }}
            }}
        }}
        progress();
        // Every glyph the pages drew *while* this table was arriving was
        // decoded from a run string that had not been read yet -- an empty
        // one, which unpacks to no strokes -- and `Cjk.of` then says "decoded"
        // so it would stay a blank glyph for the rest of the session. The home
        // page keeps painting behind the loading screen, so that is every
        // character on it. Forget the cache now that the table is whole: the
        // next paint decodes them from the real runs.
        Cjk.of.clear();
        Cjk.len.clear();
        Cjk.run.clear();
        Cjk.end = 0;
        Load.cjkLoading = 0;
        Load.cjkLoaded = 1;
    }}
}}
"""
    (NP5 / "resources.jsw").write_text(jsw, encoding="utf-8")


def list_var(target: int) -> str:
    return {
        1: "Cjk.runs", 2: "Player.EvTick", 3: "Player.EvA", 4: "Player.EvB",
        5: "Player.EvChan", 6: "Player.EvKind", 7: "Player.EvLen",
        8: "Player.EvSemis", 9: "Player.EvSlot", 10: "Player.EvSprite",
        11: "Player.EvTrk", 12: "Player.EvVoice", 13: "Player.EvIndex",
        14: "Note.tick", 15: "Note.key", 16: "Note.len", 17: "Note.trk",
        18: "Song.LyricText", 19: "Song.LyricTick",
    }[target]


def release_src(out: Path) -> None:
    src = NP5
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for item in src.glob("*.jsw"):
        shutil.copy(item, out / item.name)
    (out / "song").mkdir()
    shutil.copy(src / "song" / "song.jsw", out / "song" / "song.jsw")
    for name in ("bank", "assets"):
        (out / name).symlink_to(src / name, target_is_directory=True)
    # The release copy is where the lists start empty; the resource sprite then
    # reads them from the costumes. The debug source keeps its imports.
    # The release's fallback is the 8x bake; the debug source keeps the
    # 13-pixel one so its test projects stay small.
    (out / "cjk.tables.jsw").write_text(
        (NP5 / "cjk.tables.8x.jsw").read_text(encoding="utf-8"), encoding="utf-8")
    main = (out / "main.jsw").read_text(encoding="utf-8")
    main = main.replace("public Load.resLazy = 0;", "public Load.resLazy = 1;")
    (out / "main.jsw").write_text(main, encoding="utf-8")
    piano = (out / "piano.jsw").read_text(encoding="utf-8")
    piano = piano.replace(
        'import "assets/lists/Cjk.runs.jsa";\n',
        "public Cjk.runs = [];              // filled from the resource costumes at load\n",
    )
    (out / "piano.jsw").write_text(piano, encoding="utf-8")
    song = (out / "song" / "song.jsw").read_text(encoding="utf-8")
    song = "\n".join(line for line in song.splitlines()
                     if not line.startswith('import "song/')) + "\n"
    lists = [
        "Note.key", "Note.len", "Note.tick", "Note.trk",
        "Player.EvA", "Player.EvB", "Player.EvChan", "Player.EvKind",
        "Player.EvLen", "Player.EvSemis", "Player.EvSlot", "Player.EvSprite",
        "Player.EvTick", "Player.EvTrk", "Player.EvVoice", "Player.EvIndex",
        "Song.LyricText", "Song.LyricTick",
    ]
    decls = "\n".join(f"public {name} = [];" for name in lists)
    marker = "// Generated by tools/midi_to_fl2.py -- do not edit.\n"
    if marker not in song:
        raise SystemExit("song.jsw: generated marker not found")
    song = song.replace(marker, marker + "\n// The release starts these empty; the resource reader fills them.\n" + decls + "\n")
    (out / "song" / "song.jsw").write_text(song, encoding="utf-8")
    print(f"lazy source -> {out}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("generate", help="write resources.jsw, chunks and the raw stream")
    rel = sub.add_parser("release-src", help="make the import-free release source")
    rel.add_argument("--out", default=str(ROOT / "build" / "np5-release-src"))
    args = ap.parse_args(argv)
    if args.command == "generate":
        generate()
    else:
        generate()
        release_src(Path(args.out).expanduser())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
