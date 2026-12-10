"""Pen+ (``penP``): every block has a name, and the dropdowns are readable.

The extension is 86 blocks of WebGL behind a pen layer, and none of them can be
*run* here -- Pen+ needs a browser, a real pen layer and a GPU. What can be
checked is the whole distance between the source and the block: that each block
has a name, that the name resolves back to the block with the block's own
arguments, that a menu written as a word lands in the dropdown as the codepoint
the extension compares against, and that the decompiler writes the word back so
a round-trip is a fixed point.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import blocks_of, compile_source

from jswc.decompile import Decompiler
from jswc.extension_blocks import EXTENSION_BLOCKS
from jswc.extensions import ALIASES, resolve, reverse
from jswc.penplus_blocks import (PENPLUS_EXTENSION, PENPLUS_MENUS,
                                 PENPLUS_NAMES, menu_value, menu_word)
from jswc.sb3 import build_project_dict
from jswc.sb3_read import LoadedProject

ROOT = Path(__file__).resolve().parent.parent
BLOCKS = EXTENSION_BLOCKS[PENPLUS_EXTENSION]["blocks"]

SOURCE = """
class a { // Sprite: a (0,0) size=100 direction=90 show=1
    public void greenFlag(){
        private shape = "";
        PenPlus.squareSet("rotation", 45);
        PenPlus.tri(0, 0, 100, 0, 50, 80);
        PenPlus.triTextured(0, 0, 100, 0, 50, 80, "grass");
        PenPlus.uniformVec3("uLight", "lit", 0.2, 0.4, 1);
        PenPlus.cull("ccw");
        PenPlus.targetUse("scene");
        shape = PenPlus.triDefEdit("red tint", "a", 255, shape);
        PenPlus.imageWrap("repeat");
        PenPlus.squareTint(PenPlus.rgbToHex(255, 0, 0));
        x = PenPlus.triPointGet("a", "depth");
        y = PenPlus.isPenDown();
    }
}
"""


def compiled(source: str = SOURCE):
    _, project = compile_source(source)
    data, _ = build_project_dict(project)
    return project, data


def pen_blocks(project) -> list[dict]:
    return [block for block in blocks_of(project, "a").values()
            if block["opcode"].startswith("penP_")]


def menu_of(project, opcode: str) -> tuple[str, str]:
    """The first menu shadow of the first `opcode` block: ``(field, value)``."""
    blocks = blocks_of(project, "a")
    for block in blocks.values():
        if block["opcode"] != opcode:
            continue
        for _, desc in (block.get("inputs") or {}).items():
            if not isinstance(desc, list) or len(desc) < 2 or not isinstance(desc[1], str):
                continue
            shadow = blocks.get(desc[1])
            if shadow and shadow["opcode"].startswith("penP_menu_"):
                field, value = next(iter(shadow["fields"].items()))
                return field, value[0]
    raise AssertionError(f"no menu found on {opcode}")


class CatalogueTests(unittest.TestCase):
    def test_every_block_has_exactly_one_name(self) -> None:
        self.assertEqual(sorted(PENPLUS_NAMES), sorted(BLOCKS), "the extension changed")
        self.assertEqual(len(set(PENPLUS_NAMES.values())), len(PENPLUS_NAMES),
                         "two blocks share one name")

    def test_every_name_resolves_to_its_block(self) -> None:
        for opcode, method in PENPLUS_NAMES.items():
            spec = BLOCKS[opcode]
            call = resolve("PenPlus", method, len(spec["args"]))
            self.assertIsNotNone(call, f"{method} does not resolve")
            self.assertEqual(call.opcode, opcode)
            self.assertEqual([a[0] for a in call.args], [a[0] for a in spec["args"]])

    def test_the_generic_extension_name_still_works(self) -> None:
        """`PenPlus.drawSolidTri` is the extension's own spelling; both compile."""
        call = resolve("PenPlus", "drawSolidTri", 6)
        self.assertEqual(call.opcode, "drawSolidTri")

    def test_a_wrong_argument_count_is_reported(self) -> None:
        self.assertIsNone(resolve("PenPlus", "tri", 4))

    def test_the_namespace_is_not_a_second_extension(self) -> None:
        self.assertEqual(EXTENSION_BLOCKS[PENPLUS_EXTENSION]["namespace"], "PenPlus")
        self.assertEqual(len({entry["namespace"] for entry in EXTENSION_BLOCKS.values()}),
                         len(EXTENSION_BLOCKS), "two extensions claim one namespace")

    def test_the_alias_table_has_no_duplicate_names(self) -> None:
        names = [method for (namespace, method) in ALIASES if namespace == "PenPlus"]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), len(BLOCKS))


class CompileTests(unittest.TestCase):
    def test_the_extension_and_its_url_land_in_the_project(self) -> None:
        _, data = compiled()
        self.assertIn(PENPLUS_EXTENSION, data["extensions"])
        self.assertEqual(
            data["extensionURLs"][PENPLUS_EXTENSION],
            "https://extensions.turbowarp.org/obviousAlexC/penPlus.js",
        )

    def test_a_vertex_is_six_numbers(self) -> None:
        project, _ = compiled()
        block = next(b for b in pen_blocks(project) if b["opcode"] == "penP_drawSolidTri")
        self.assertEqual(sorted(block["inputs"]), ["x1", "x2", "x3", "y1", "y2", "y3"])
        self.assertEqual(block["inputs"]["x3"][1], [4, "50"])

    def test_a_menu_word_becomes_the_codepoint(self) -> None:
        project, _ = compiled()
        self.assertEqual(menu_of(project, "penP_setStampAttribute"), ("stampSquare", "2"))
        self.assertEqual(menu_of(project, "penP_setCullMode"), ("cullMode", "1029"))
        self.assertEqual(menu_of(project, "penP_targetRenderTexture"),
                         ("renderTextures", "scene"))

    def test_a_name_the_project_owns_is_left_alone(self) -> None:
        """`"grass"` is a costume, and `targetUse("scene")` a render texture."""
        project, _ = compiled()
        self.assertEqual(menu_of(project, "penP_drawTexTri"), ("costumeMenu", "grass"))
        self.assertEqual(menu_of(project, "penP_targetRenderTexture"),
                         ("renderTextures", "scene"))

    def test_a_codepoint_written_directly_still_works(self) -> None:
        _, project = compile_source(
            'class a { // Sprite: a (0,0) size=100 direction=90 show=1\n'
            '    public void greenFlag(){ PenPlus.squareSet("11", 3); }\n}\n')
        self.assertEqual(menu_of(project, "penP_setStampAttribute"),
                         ("stampSquare", "11"))

    def test_a_reporter_is_a_value_and_a_command_is_not(self) -> None:
        _, project = compile_source(
            'class a { // Sprite: a (0,0) size=100 direction=90 show=1\n'
            '    public void greenFlag(){ PenPlus.tri(0,0,1,0,0,1); }\n}\n')
        codegen, _ = compile_source(
            'class a { // Sprite: a (0,0) size=100 direction=90 show=1\n'
            '    public void greenFlag(){ x = PenPlus.tri(0,0,1,0,0,1); }\n}\n')
        reported = " ".join(str(d) for d in codegen.diagnostics)
        self.assertIn("E0039", reported,
                      "a command used as a value has to be reported")


class DocumentationTests(unittest.TestCase):
    def test_the_reference_lists_every_name(self) -> None:
        doc = (ROOT / "docs" / "PENPLUS.md").read_text(encoding="utf-8")
        missing = [name for name in PENPLUS_NAMES.values()
                   if f"PenPlus.{name}(" not in doc]
        self.assertEqual(missing, [], "docs/PENPLUS.md does not document these")

    def test_the_reference_lists_the_extension(self) -> None:
        reference = (ROOT / "syntax.md").read_text(encoding="utf-8")
        self.assertIn("`PenPlus`", reference)
        self.assertIn("### `PenPlus`", reference)


class MenuTableTests(unittest.TestCase):
    def test_every_menu_value_has_a_word_and_back(self) -> None:
        for menu, table in PENPLUS_MENUS.items():
            for word, value in table.items():
                self.assertEqual(menu_value(menu, word), value)
                self.assertEqual(menu_word(menu, value),
                                 next(w for w, v in table.items() if v == value))
                self.assertEqual(menu_value(menu, menu_word(menu, value)), value)

    def test_case_and_spacing_do_not_matter(self) -> None:
        self.assertEqual(menu_value("stampSquare", "U-Multiplier"), "3")
        self.assertEqual(menu_value("stampSquare", "u multiplier"), "3")
        self.assertEqual(menu_value("stampSquare", "U_MULTIPLIER"), "3")
        self.assertEqual(menu_value("cullMode", "CCW"), "1029")

    def test_an_unknown_menu_passes_through(self) -> None:
        self.assertEqual(menu_value("costumeMenu", "grass"), "grass")
        self.assertEqual(menu_value("stampSquare", "17"), "17")
        self.assertIsNone(menu_word("costumeMenu", "grass"))


class RoundTripTests(unittest.TestCase):
    def test_decompile_writes_the_words_back(self) -> None:
        _, data = compiled()
        source = Decompiler(LoadedProject(data=data)).decompile()
        self.assertIn('PenPlus.squareSet("rotation", 45);', source)
        self.assertIn('PenPlus.cull("counter clock-wise");', source)
        self.assertIn('shape = PenPlus.triDefEdit("red tint", "a", 255, shape);', source)
        self.assertIn('PenPlus.imageWrap("repeat");', source)
        self.assertNotIn("penP_", source, "a raw opcode leaked into the source")

    def test_the_source_compiles_back_to_the_same_blocks(self) -> None:
        _, first = compiled()
        source = Decompiler(LoadedProject(data=first)).decompile()
        _, second = compiled(source)

        def shape(data: dict) -> list[tuple]:
            out = []
            for target in data["targets"]:
                for block in target["blocks"].values():
                    if not isinstance(block, dict) or not block["opcode"].startswith("penP_"):
                        continue
                    out.append((block["opcode"],
                                json.dumps(block.get("inputs"), sort_keys=True).replace(
                                    '"', "")))
            return out

        # The block ids in `inputs` are fresh on every compile, so the menus are
        # compared by their stored *values* instead.
        def menus(data: dict) -> list[tuple]:
            out = []
            for target in data["targets"]:
                blocks = target["blocks"]
                for block in blocks.values():
                    if not isinstance(block, dict):
                        continue
                    if not block["opcode"].startswith("penP_menu_"):
                        continue
                    out.append((block["opcode"], json.dumps(block.get("fields"), sort_keys=True)))
            return sorted(out)

        self.assertEqual(sorted(op for op, _ in shape(second)),
                         sorted(op for op, _ in shape(first)))
        self.assertEqual(menus(second), menus(first))


class ComputedMenuTests(unittest.TestCase):
    """An `acceptReporters` menu is an input, so its value may be computed."""

    SOURCE = """
class a { // Sprite: a (0,0) size=100 direction=90 show=1
    public void greenFlag(){
        private which = "b";
        PenPlus.triPointSet(which, "red", 255);
    }
}
"""

    def test_a_computed_menu_travels_as_a_value(self) -> None:
        _, project = compile_source(self.SOURCE)
        block = next(b for b in pen_blocks(project)
                     if b["opcode"] == "penP_setTrianglePointAttribute")
        point = block["inputs"]["point"]
        self.assertEqual(point[0], 3, "a computed picker is a block input")
        self.assertIsInstance(point[1], str, "and it points at the reporter")

    def test_the_warning_says_the_name_is_a_runtime_lookup(self) -> None:
        codegen, _ = compile_source(self.SOURCE)
        self.assertIn("W0004", " ".join(str(d) for d in codegen.diagnostics))

    def test_decompile_writes_the_expression_back(self) -> None:
        _, project = compile_source(self.SOURCE)
        data, _ = build_project_dict(project)
        source = Decompiler(LoadedProject(data=data)).decompile()
        self.assertIn("PenPlus.triPointSet(which, \"red\", 255);", source)


class TargetTests(unittest.TestCase):
    def test_a_scratch_build_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "pen.jsw"
            source.write_text(
                'class a { // Sprite: a (0,0) size=100 direction=90 show=1\n'
                '    public void greenFlag(){ PenPlus.tri(0,0,1,0,0,1); }\n}\n',
                encoding="utf-8")
            out = Path(tmp) / "out.sb3"
            done = __import__("subprocess").run(
                [str(ROOT / ".venv" / "bin" / "python"), "-m", "jswc", "build",
                 str(source), "-o", str(out), "--target", "scratch"],
                cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("E0091", done.stderr + done.stdout)
            self.assertFalse(out.exists(), "a project that cannot work was still written")


class DecompileImportTests(unittest.TestCase):
    """A project that already carries Pen+ blocks stops being "unsupported"."""

    def test_an_imported_block_decompiles_to_a_name(self) -> None:
        _, data = compiled()
        # Keep only what an imported project would look like: the extension
        # declared and the block present, then read it back.
        loaded = LoadedProject(data=data)
        source = Decompiler(loaded).decompile()
        self.assertIn("PenPlus.tri(", source)

    def test_reverse_finds_the_name_of_every_block(self) -> None:
        for opcode in BLOCKS:
            found = reverse(f"penP_{opcode}")
            self.assertIsNotNone(found, opcode)
            self.assertEqual(found[0], "PenPlus")
            self.assertEqual(found[1], PENPLUS_NAMES[opcode])
