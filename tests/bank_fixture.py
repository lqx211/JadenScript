"""A tiny sample bank for the tests that need one, baked once and shared.

The bank the project *ships* is a thinned 2.9 GB font: 182 MB on disk, an 89 MB
project. That is the right thing to publish and the wrong thing to copy into a
temp directory ten times per test run, which is what these tests used to do when
they took `userspace/np5/bank` as it came.

So they take a bank built for them instead: a handful of the shareware `gm.sf2`'s
programs and three drum kits, every sample at its own density. What the tests
assert is *behaviour* -- which program a note resolves to, that two sounding
notes never share a slot, that the pitch correction lands the note -- and none of
that is a property of the font, only of the tables the baker derives from it.

The bake is cached in `build/test-bank` and only redone when the flags change,
so a full test run pays for it once.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build" / "test-bank"
#: The programs the fixtures need: a piano, an e-piano, an organ, a violin, a
#: flute, the square lead a black-MIDI test asks for, the seashore a long-note
#: test holds for six seconds, and the standard kit (plus two kits a GM2 file
#: picks by number).
PROGRAMS = "0,4,16,24,40,48,73,80,122"
KITS = "0,16,24"

# Bump when the baker emits a table the voice needs: the cache is keyed on the
# flags alone, and a bank baked before `VoiceSecs` existed has no such list.
# 3: `Bank.voice` and `Bank.semis` became run-length tables (`Bank.vAt/vLen/vVal`
# and `Bank.sAt/sLen/sVal`), which is what the loader reads now.
VERSION = 3
STAMP = OUT / "test-bank.json"


def _font() -> Path | None:
    for candidate in (
        Path.home() / "Documents" / "MuseScore3" / "SoundFonts" / "gm.sf2",
        Path.home() / "Downloads" / "gm.sf2",
    ):
        if candidate.exists():
            return candidate
    return None


def fixture_bank() -> Path:
    """The bank directory, baked on first use. `bank.json` is inside it."""
    want = {"version": VERSION, "programs": PROGRAMS, "kits": KITS}
    if (OUT / "bank.json").exists() and STAMP.exists():
        try:
            if json.loads(STAMP.read_text(encoding="utf-8")) == want:
                return OUT
        except json.JSONDecodeError:
            pass
    font = _font()
    if font is None:
        raise RuntimeError("no gm.sf2 to build the test bank from")
    subprocess.run(
        [sys.executable, str(ROOT / "tools" / "sf2_bank.py"), "build", str(font),
         "-o", str(OUT), "--programs", PROGRAMS, "--kits", KITS,
         "--sustain", "3", "--decay", "3", "--voice", "../voice.inc.jsw",
         "--prefix", "bank/"],
        cwd=ROOT, check=True, capture_output=True,
    )
    STAMP.write_text(json.dumps(want), encoding="utf-8")
    return OUT
