"""The costume stream: the plan, the PNG chunks and the source lists agree.

The browser test is the one that proves the loader runs; these are the parts a
wrong byte order or a stale chunk would break before it got there.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import bmp_pack  # noqa: E402
import np5_resources  # noqa: E402


class ResourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.assets = np5_resources.NP5 / "assets" / "resources"
        cls.manifest = json.loads((cls.assets / "manifest.json").read_text(encoding="utf-8"))
        cls.stream, cls.plan = np5_resources.build_stream()

    def test_the_committed_manifest_is_the_one_the_source_makes(self) -> None:
        self.assertEqual(self.plan, self.manifest["tables"])
        self.assertEqual(np5_resources.values("assets/lists/Cjk.val.jsa"),
                         list(np5_resources.font_bake_cjk.ALPHABET))

    def test_every_table_decodes_to_its_source_list(self) -> None:
        for table in self.manifest["tables"]:
            with self.subTest(table=table["list"]):
                got = self._decode(table)
                want = np5_resources.values(table["file"])
                self.assertEqual(got, want)
                self.assertEqual(len(got), table["count"])

    def _decode(self, table: dict) -> list:
        out = []
        off = table["offset"]
        for _ in range(table["count"]):
            if table["kind"] == 0:
                raw = self.stream[off:off + table["width"]]
                off += table["width"]
                value = int.from_bytes(raw, "big", signed=bool(table["signed"]))
                if table["scale"] != 1:
                    value /= table["scale"]
                out.append(value)
            else:
                length = int.from_bytes(self.stream[off:off + 2], "big")
                off += 2
                raw = self.stream[off:off + length]
                off += length
                if table["list"] == "Cjk.runs":
                    out.append("".join(
                        np5_resources.font_bake_cjk.ALPHABET[b] for b in raw))
                else:
                    out.append(raw.decode("ascii"))
        return out

    def test_the_chunks_hold_the_stream_bit_for_bit(self) -> None:
        meta = self.manifest
        data = b""
        for n in range(meta["chunks"]):
            bits = bmp_pack.read_png(self.assets / f"chunk{n + 1}.png")
            cells = bytearray()
            for y in range(meta["band"], meta["band"] + meta["rows"]):
                for x in range(1, 1 + meta["cols"]):
                    cell = y * bmp_pack.W + x
                    cells.append((bits[cell >> 3] >> (7 - (cell & 7))) & 1)
            packed = bytearray((meta["capacity"] * 8 + 7) // 8)
            for i in range(min(len(cells), meta["capacity"] * 8)):
                if cells[i]:
                    packed[i >> 3] |= 1 << (7 - (i & 7))
            data += packed
        self.assertEqual(data[:len(self.stream)], self.stream)

    def test_a_chinese_title_loads_the_fallback_even_in_english(self) -> None:
        """A title is data, and the interface's own 324 glyphs do not cover it.

        The fallback is read only when it is needed -- the reader chose Chinese,
        or the song's title has a character the Latin face has none of. Without
        that second reason the example song's Chinese title drew as a row of the
        boxes that mean "no glyph" on an English menu, which is what the boxes
        were there for and not what a title is.
        """
        jsw = (np5_resources.NP5 / "resources.jsw").read_text(encoding="utf-8")
        self.assertIn("Load.cjkWanted = 1", jsw, "the title scan sets the flag")
        self.assertIn("Set.lang == 1 || Load.cjkWanted == 1", jsw,
                      "and the watch reads it beside the language")
        # The scan is at the end of the song read, not before it: `Pte.chars` is
        # in project.json, but `Song.title` is only the loaded song's once the
        # loader has run.
        self.assertLess(jsw.index("Load.resources = 1;"), jsw.index("Load.cjkWanted = 0;"),
                        "the title is scanned after the song is in")

    def test_the_cjk_scan_forgets_glyphs_decoded_from_a_partial_table(self) -> None:
        """A glyph decoded before its run string arrives must not stay blank.

        The home page keeps painting behind the loading screen while the Chinese
        fallback is being read. Each Chinese character is looked up and decoded
        on the spot, and one whose run string has not been read yet unpacks to no
        strokes -- while `Cjk.of` records the cell as decoded. That cell would
        draw nothing for the rest of the session, which is exactly what happened:
        every Chinese word on the menu came up blank. The scan has to clear the
        cache after the last run, not only before the first.
        """
        jsw = (np5_resources.NP5 / "resources.jsw").read_text(encoding="utf-8")
        body = jsw[jsw.index("public void resCjk()"):]
        body = body[:body.index("Load.cjkLoaded = 1")]
        self.assertGreater(body.rindex("Cjk.of.clear();"),
                           body.rindex("addText(_rTarget, _rS);"),
                           "resCjk clears the decode cache only before the read")


if __name__ == "__main__":
    unittest.main()
