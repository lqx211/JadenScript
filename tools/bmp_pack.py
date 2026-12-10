#!/usr/bin/env python3
"""Pack a file into black-and-white 480 x 360 PNG costumes, and read them back.

The point of the exercise: a costume is a `.png` inside the `.sb3`, so it is
counted against Scratch's ten-megabyte *asset* limit and not against the five
megabytes of `project.json`. A bitmap is therefore a data channel the project
can afford -- `sensing_touchingcolor` is the only pixel readback Scratch has,
and one test per pixel turns a shown costume into bytes.

Layout, and it is deliberately the dumbest one:

    the *top left* pixel is bit 7 of the first byte, and bit 0 is eight pixels
    to the right; the next byte starts the next eight pixels. A set bit is
    `#000000`, a clear bit is `#ffffff`. 480 x 360 is 172,800 pixels, which is
    21,600 bytes a costume -- 43,200 nibbles, 86,400 half-bytes of hex.

The PNG itself is 8-bit RGBA, not 1-bit: Scratch resizes every bitmap costume
to resolution 2 on load, and its resize path turns a sub-byte image into noise
in the renderer. One byte a pixel still compresses: a MIDI's bits are random
enough to cost about 8 kB, and a sparse picture far less. The alpha channel is
255 on every data pixel; `band` can make the top rows transparent for a caller
that needs the pen layer to show through.

    python3 bmp_pack.py pack  ~/MIDI/a.mid  out/        # -> out/chunk1.png, ...
    python3 bmp_pack.py check out/ a.mid                # reads the PNGs back
"""

from __future__ import annotations

import json
import sys
import zlib
from pathlib import Path

W, H = 480, 360                      # one stage
CAP = W * H // 8                     # bytes a costume holds
CHUNK_MAGIC = b"BMPK"


def write_png(path: Path, bits: bytearray) -> None:
    write_png_at(path, W, H, bits)


def write_png_at(path: Path, width: int, height: int, bits: bytearray,
                 band: int = 0) -> None:
    """An 8-bit RGBA PNG, white paper and black ink, no filters.

    Not 1-bit: Scratch resizes every bitmap costume to resolution 2 on load,
    and its resize path mishandles a sub-byte image -- a 1-bit costume that
    looks right in a decoder arrives in the renderer as noise. One byte a
    pixel is what every bitmap costume in a Scratch project already is, and
    zlib still compresses the long white runs to a few kilobytes.

    `band` makes the top rows transparent instead. A storage costume covers
    the pen layer, so the loader's text *is* pen strokes behind it: the text
    band has to be a hole in the bitmap, not white paper. The data grid is
    then written below the band, and the reader never enters it. Written by
    hand because Pillow is not a dependency of the build and the format at
    this depth is three lines of header.
    """
    stride = (width + 7) // 8
    rows = bytearray()
    for y in range(height):
        rows.append(0)                                   # filter: none
        if y < band:
            rows.extend(bytes((0, 0, 0, 0)) * width)
            continue
        base = y * stride
        for x in range(width):
            bit = (bits[base + (x >> 3)] >> (7 - (x & 7))) & 1
            rows.extend((0, 0, 0, 255) if bit else (255, 255, 255, 255))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return (len(body).to_bytes(4, "big") + tag + body
                + zlib.crc32(tag + body).to_bytes(4, "big"))

    # Bitmap resolution 1 is upscaled to 2 by Scratch, so every source pixel
    # is 2 render pixels. Colour type 6 is RGBA: the transparent band is what
    # lets the pen text through; the data pixels stay opaque.
    ihdr = (width.to_bytes(4, "big") + height.to_bytes(4, "big")
            + bytes([8, 6, 0, 0, 0]))                    # depth 8, RGBA, no interlace
    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", ihdr)
                     + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
                     + chunk(b"IEND", b""))


def bits_of(data: bytes) -> bytearray:
    """Bytes into the costume's bit grid, left to right.

    The copy is byte for byte, which is what puts bit 7 of the first byte on
    the top-left pixel: the writer walks the bit grid left to right, so the
    first pixel of a row is the high bit of the first byte.
    """
    stride = (W + 7) // 8
    total = stride * H
    out = bytearray(total)
    for i, b in enumerate(data):
        if i >= total:
            break
        out[i] = b
    return out


def grid_bits(data: bytes, left: int = 1, top: int = 1,
              cols: int = 478, rows: int = 358) -> bytearray:
    """Bytes into an inset grid of the costume, with a one-pixel white border.

    A 1x1 reader cannot be placed on the outermost pixels on a fenced stage:
    `set x to -240` is clamped, and the first column would be read twice. The
    inset leaves the border empty and gives the reader only positions that are
    reachable in both Scratch and TurboWarp.

    This is a *bit* grid, not a byte copy: bit 7 of the input goes to the
    top-left of the inset, and the next bit is one pixel right, wrapping at
    `cols`. `cols` is 478, so a row is not byte-aligned and the readback has to
    walk bit by bit.
    """
    stride = (W + 7) // 8
    out = bytearray(stride * H)
    for i in range(min(len(data) * 8, cols * rows)):
        if (data[i >> 3] >> (7 - (i & 7))) & 1:
            cell = (top + i // cols) * W + left + i % cols
            out[cell >> 3] |= 1 << (7 - (cell & 7))
    return out


def grid_capacity(cols: int = 478, rows: int = 358) -> int:
    return (cols * rows) // 8


def pack(src: Path, out: Path) -> None:
    raw = src.read_bytes()
    out.mkdir(parents=True, exist_ok=True)
    count = (len(raw) + CAP - 1) // CAP
    for n in range(count):
        piece = raw[n * CAP:(n + 1) * CAP]
        write_png(out / f"chunk{n + 1}.png", bits_of(piece))
    (out / "manifest.json").write_text(json.dumps({
        "name": src.name,
        "bytes": len(raw),
        "chunks": count,
        "capacity": CAP,
        "width": W, "height": H,
    }, indent=2) + "\n", encoding="utf-8")
    print(f"{src.name}: {len(raw)} bytes -> {count} costume(s) of {CAP} bytes")
    for n in range(count):
        p = out / f"chunk{n + 1}.png"
        print(f"  {p.name}  {p.stat().st_size} bytes on disk")


def read_png(path: Path, width: int = W, height: int = H) -> bytes:
    """The bits of a PNG this file wrote, back out as packed bytes."""
    blob = path.read_bytes()
    pos, idat = 8, b""
    color = 0
    while pos < len(blob):
        length = int.from_bytes(blob[pos:pos + 4], "big")
        tag = blob[pos + 4:pos + 8]
        body = blob[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            color = body[9]
        if tag == b"IDAT":
            idat += body
        pos += 12 + length
    rows = zlib.decompress(idat)
    stride = (width + 7) // 8
    out = bytearray(stride * height)
    bpp = 4 if color == 6 else 1
    for y in range(height):
        base = y * (1 + width * bpp) + 1
        for x in range(width):
            if bpp == 4:
                r, g, b, a = rows[base + 4 * x:base + 4 * x + 4]
                dark = a > 0 and r < 128 and g < 128 and b < 128
            else:
                dark = rows[base + x] < 128
            if dark:
                cell = y * width + x
                out[cell >> 3] |= 1 << (7 - (cell & 7))
    return bytes(out)


def check(folder: Path, expect: Path) -> int:
    meta = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    data = b""
    for n in range(meta["chunks"]):
        data += read_png(folder / f"chunk{n + 1}.png")
    data = data[:meta["bytes"]]
    same = data == expect.read_bytes()
    print(f"read back {len(data)} bytes, "
          f"{'identical' if same else 'DIFFERENT'} to {expect.name}")
    print("hex head:", data[:16].hex(" "))
    return 0 if same else 1


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    if sys.argv[1] == "pack":
        pack(Path(sys.argv[2]).expanduser(), Path(sys.argv[3]))
    elif sys.argv[1] == "check":
        raise SystemExit(check(Path(sys.argv[2]), Path(sys.argv[3]).expanduser()))
    else:
        raise SystemExit(__doc__)
