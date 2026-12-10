"""The `project.json` minifier: what it rewrites, and what it must not.

The property that matters is not "it is smaller" -- that is easy -- but "the
project still is the same project". Two things check that here: the decompiled
source of a built project has to be identical whether or not the build was
minified, and the pass has to be *idempotent* (running it on its own output
changes nothing), which is only true if every id it renames it renames
everywhere.

`docs/MINIFY.md` holds the measurements and the format notes this implements.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from tests.helpers import compile_source

from jswc.minify import (ASSET_LIMIT, JSON_LIMIT, Report, _primitive_ids,
                         _rename_primitive_ids, check_project, encoded_size, minify_project)
from jswc.sb3 import build_project_dict

ROOT = Path(__file__).resolve().parent.parent

#: Two sprites, so a global variable's id is quoted from a *sprite's* block --
#: the case that a per-target rewrite gets wrong, and the reason the id map is
#: one map for the whole project.
SOURCE = """
stage: tempo = 60;
class Stage {
    public Tick.tick = 0;
    public void greenFlag(){
        public Rows.items = [];
    }
}
class alpha { // Sprite: alpha (0,0) size=100 direction=90 show=1
    public void greenFlag(){
        Tick.tick = 3;
        Rows.items.add("alpha");
        Sound.playSound("pop");
    }
}
class beta { // Sprite: beta (0,0) size=100 direction=90 show=1
    public void greenFlag(){
        public Local.n = Tick.tick;
        Rows.items.add("beta");
        // `Control.broadcast`, not `broadcast`: only this form puts the message
        // id inside `BROADCAST_INPUT`, which is the shape this file is about.
        Control.broadcast("go");
    }
}
"""


def _project_dict(source: str = SOURCE) -> dict:
    _, project = compile_source(source)
    data, _asset = build_project_dict(project)
    return data


def _quoted_ids(data: dict) -> list[str]:
    """Every id an input primitive quotes -- a broadcast, variable or list."""
    out: list[str] = []
    for target in data["targets"]:
        for block in target["blocks"].values():
            if not isinstance(block, dict):
                continue
            for desc in (block.get("inputs") or {}).values():
                out += _primitive_ids(desc)
    return out


class MinifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    # -- what it does ------------------------------------------------------

    def test_it_shrinks_the_project_and_keeps_it_valid(self) -> None:
        data = _project_dict()
        before = encoded_size(data)
        report = minify_project(data)
        self.assertGreater(report.saved, 0, report)
        self.assertEqual(report.after, encoded_size(data), "the report must match")
        self.assertEqual(report.before, before)
        self.assertEqual(check_project(data), [], "the rewrite left a dangling reference")

    def test_minifying_twice_changes_nothing(self) -> None:
        """An id renamed on one side and not the other would show up here.

        The second pass has no long ids left to shorten and no default fields
        left to drop, so any difference means the first pass produced something
        it would not accept itself.
        """
        data = _project_dict()
        minify_project(data)
        once = json.dumps(data, sort_keys=True)
        report = minify_project(data)
        self.assertEqual(report.saved, 0, f"a second pass saved {report.saved} bytes")
        self.assertEqual(json.dumps(data, sort_keys=True), once)

    def test_ids_are_short_and_safe(self) -> None:
        data = _project_dict()
        minify_project(data)
        ids: list[str] = []
        for target in data["targets"]:
            ids += list(target["blocks"])
            for kind in ("variables", "lists", "broadcasts"):
                ids += list(target.get(kind) or {})
        self.assertEqual(len(ids), len(set(ids)), "two objects share one id")
        for ident in ids:
            self.assertFalse(ident[0].isdigit(),
                             f"{ident!r} starts with a digit: integer-like keys sort "
                             "first in Object.keys, and hats start in key order")
            self.assertTrue(all(c.isalnum() for c in ident), f"{ident!r} is not alnum")
        self.assertLess(max(len(i) for i in ids), 20, "no id should stay 20 characters")

    def test_the_containers_keep_their_shape(self) -> None:
        """`variables`/`lists` are {id: [name, value]}; `broadcasts` is {id: name}.

        The broadcast container is the one that is upside down, and writing it
        as `[id, name]` fails scratch-vm's schema validation outright.
        """
        _, project = compile_source(SOURCE)
        data, _ = build_project_dict(project)
        solid = {
            t["name"]: (
                {v[0] for v in (t.get("variables") or {}).values()},
                {v[0] for v in (t.get("lists") or {}).values()},
                set((t.get("broadcasts") or {}).values()),
            )
            for t in data["targets"]
        }
        minify_project(data)
        after = {
            t["name"]: (
                {v[0] for v in (t.get("variables") or {}).values()},
                {v[0] for v in (t.get("lists") or {}).values()},
                set((t.get("broadcasts") or {}).values()),
            )
            for t in data["targets"]
        }
        self.assertEqual(after, solid, "a name or a payload changed, not just an id")

    def test_a_monitor_follows_its_variable(self) -> None:
        """`monitors[*].params.id` is a variable id, and the VM looks it up."""
        data = _project_dict()
        data["monitors"] = [{
            "id": "SomeMonitor", "mode": "default", "opcode": "data_variable",
            "params": {"VARIABLE": "Tick.tick"}, "spriteName": None,
            "value": 42, "width": 0, "height": 0, "x": 5, "y": 5, "visible": True,
        }]
        stage = next(t for t in data["targets"] if t.get("isStage"))
        # The monitor names the variable by id in the real format.
        tick_id = next(k for k, v in stage["variables"].items() if v[0] == "Tick.tick")
        data["monitors"][0]["params"]["id"] = tick_id
        minify_project(data)
        new_tick = next(k for k, v in stage["variables"].items() if v[0] == "Tick.tick")
        self.assertEqual(data["monitors"][0]["params"]["id"], new_tick,
                         "the monitor must point at the renamed variable")
        self.assertEqual(data["monitors"][0]["value"], 0,
                         "the saved value is re-read from the variable at run time")

    def test_an_id_quoted_by_an_input_primitive_is_renamed_too(self) -> None:
        """`broadcast("x")` writes `BROADCAST_INPUT: [1, [11, "m0", "<id>"]]`.

        The id is inside a list in the input, so a rewrite that only looks at
        the input's own slots leaves it stale -- and the VM looks a broadcast up
        by id *first* (`lookupBroadcastByInputValue`), so a stale id is a
        message that is never sent. That is a silent no-op, not a crash.
        """
        data = _project_dict()
        before = _quoted_ids(data)
        self.assertTrue(before, "the fixture no longer broadcasts anything")
        minify_project(data)
        stage = next(t for t in data["targets"] if t.get("isStage"))
        messages = set(stage.get("broadcasts") or {})
        self.assertEqual(check_project(data), [])
        after = _quoted_ids(data)
        self.assertEqual(len(after), len(before))
        for ident in after:
            self.assertIn(ident, messages,
                          f"{ident!r} is quoted by a block but is not a broadcast")
        self.assertNotEqual(after, before, "the ids were left as they were")

    def test_the_check_reports_an_id_a_primitive_quotes(self) -> None:
        data = _project_dict()
        minify_project(data)
        patched = False
        for target in data["targets"]:
            for block in target["blocks"].values():
                if not isinstance(block, dict):
                    continue
                for desc in (block.get("inputs") or {}).values():
                    if _primitive_ids(desc):
                        _rename_primitive_ids(desc, lambda _id: "nowhere")
                        patched = True
                        break
                if patched:
                    break
            if patched:
                break
        self.assertTrue(patched, "the fixture has no primitive to break")
        issues = check_project(data)
        self.assertTrue(any("nowhere" in issue for issue in issues), issues)

    def test_the_default_fields_go_and_next_stays(self) -> None:
        data = _project_dict()
        minify_project(data)
        for target in data["targets"]:
            for ident, block in (target["blocks"] or {}).items():
                if not isinstance(block, dict):
                    continue
                # `shadow: true` is a real shadow block and must stay; only the
                # false one means nothing.
                self.assertNotEqual(block.get("shadow"), False,
                                    f"{ident} kept shadow: false")
                self.assertNotEqual(block.get("topLevel"), False,
                                    f"{ident} kept topLevel: false")
                if not block.get("topLevel"):
                    self.assertNotIn("x", block, ident)
                    self.assertNotIn("y", block, ident)
                self.assertNotEqual(block.get("inputs"), {}, f"{ident} kept empty inputs")
                self.assertNotEqual(block.get("fields"), {}, f"{ident} kept empty fields")
                # `next` is written even when null: scratch-vm's own serializer
                # says leaving it out breaks block execution.
                self.assertIn("next", block, f"{ident} lost its next")

    def test_the_size_verdict_names_both_limits(self) -> None:
        report = Report(after=JSON_LIMIT + 1, largest_asset=ASSET_LIMIT + 1)
        lines = report.size_verdict()
        self.assertIn("OVER", lines[0])
        self.assertIn("OVER", lines[1])
        self.assertTrue(report.over_limit())
        report = Report(after=1, largest_asset=1)
        self.assertFalse(report.over_limit())
        self.assertIn("OK", report.size_verdict()[0])

    # -- the check catches a broken rewrite --------------------------------

    def test_the_check_reports_a_dangling_reference(self) -> None:
        data = _project_dict()
        minify_project(data)
        target = next(t for t in data["targets"] if t.get("blocks"))
        ident = next(iter(target["blocks"]))
        target["blocks"][ident]["next"] = "no-such-block"
        issues = check_project(data)
        self.assertTrue(any("does not exist" in issue for issue in issues), issues)

    # -- end to end --------------------------------------------------------

    def _build(self, output: Path, *flags: str) -> str:
        done = subprocess.run(
            [sys.executable, "-m", "jswc", "build", str(ROOT / "examples" / "hello.jsw"),
             "-o", str(output), *flags],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def _decompile(self, project: Path) -> str:
        out = self.dir / (project.stem + ".jsw")
        done = subprocess.run(
            [sys.executable, "-m", "jswc", "decompile", str(project), "-o", str(out)],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return out.read_text()

    def test_a_minified_build_decompiles_to_the_same_source(self) -> None:
        plain = self.dir / "plain.sb3"
        small = self.dir / "small.sb3"
        self._build(plain)
        self._build(small, "--minify")
        self.assertEqual(self._decompile(plain), self._decompile(small))
        with zipfile.ZipFile(plain) as a, zipfile.ZipFile(small) as b:
            before = len(a.read("project.json"))
            after = len(b.read("project.json"))
        self.assertLess(after, before, f"{after} is not smaller than {before}")

    def test_the_cli_reports_the_scratch_limits(self) -> None:
        output = self.dir / "reported.sb3"
        text = self._build(output, "--minify")
        self.assertIn("Scratch limit", text)
        self.assertIn("OK", text)

    def test_the_standalone_command_rewrites_an_existing_sb3(self) -> None:
        plain = self.dir / "again.sb3"
        self._build(plain)
        small = self.dir / "again-min.sb3"
        done = subprocess.run(
            [sys.executable, "-m", "jswc", "minify", str(plain), "-o", str(small)],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self._decompile(plain), self._decompile(small),
                         "the rewrite changed what the project does")
        with zipfile.ZipFile(plain) as a, zipfile.ZipFile(small) as b:
            self.assertEqual(sorted(a.namelist()), sorted(b.namelist()),
                             "the assets must be carried over untouched")
            self.assertLess(len(b.read("project.json")), len(a.read("project.json")))


if __name__ == "__main__":
    unittest.main()
