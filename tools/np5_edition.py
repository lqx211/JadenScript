#!/usr/bin/env python3
"""Build an *edition* of NotePlayer V5: the same player, another sample bank.

The public project carries thinned ``LX5_GM2_Complete.sf2`` (see ``BANK_*`` in
the Makefile). An edition exists for a *different* font, or for a different
density of the same one: ``MS_Basic.sf2`` is 489 MB of samples, and its piano
alone is more than the whole public bank -- but a Scratch project is loaded into
a browser, where every sound is fetched and decoded before the first note, so
the bank has to be *chosen*, not copied. ``--programs`` is that choice.

What the edition is::

    build/np5_msbasic/
        src/            main.jsw and its modules, a copy of userspace/np5
        src/bank/       the new bank (sounds/, bank.json, map.jsw, ...)
    build/np5_msbasic.sb3

The sources are copied rather than forked -- there is one NotePlayer, and an
edition is that player with another bank and a song re-voiced against it. The
copy is what lets ``import "bank/map.jsw"`` keep resolving: a `.jsw` import is a
path relative to the file that names it.

    python3 tools/np5_edition.py build build/np5_msbasic \\
        --sf2 ~/Documents/MuseScore3/SoundFonts/MS_Basic.sf2 \\
        --programs 0,4,6,11,19,24,25,32,40,41,42,46,48,52,56,57,61,68,71,73,74

A font that records one sample per key -- and per velocity layer -- needs two
more knobs, because a hundred instruments at that density is half a gigabyte:

    --keys 6      start from six samples an instrument, spread across the keys
    --max-gap 6   and add back any that a note would otherwise have to reach
                  more than six semitones for
    --trim 2.5    cut every sample to 2.5 s (a six-second piano tail is half a
                  megabyte for a decay nobody hears)

`--max-gap` is the knob that decides pitch accuracy: six picks over a piano land
16-20 semitones apart, so a note in between is transposed ten semitones and that
is heard. Capped at six the piano fills out to thirteen samples and the worst
stretch is four.

`LX5_GM2_Complete` (2.9 GB, 6603 samples of six seconds) bakes to 536 MB at full
density, 143 MB at ``--keys 6 --max-gap 6 --trim 2.5`` and 69 MB at
``--keys 6 --max-gap 12 --trim 2.5``.

The bake is the slow part (minutes for a font this size) and is skipped when
``bank/stamp.json`` already records the same font, programs and lengths, so an
edit to a `.jsw` rebuilds the project in seconds.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

#: The bank's own sources, copied from the public tree and re-baked. Everything
#: the compiler needs sits beside `main.jsw`, so the whole module set comes along.
MODULES = "*.jsw"
KEEP = ("assets",)


def run(cmd: list[str]) -> None:
    print("  " + " ".join(str(part) for part in cmd))
    subprocess.run([str(part) for part in cmd], cwd=ROOT, check=True)


def stamp_of(args) -> dict:
    return {
        "sf2": str(Path(args.sf2).expanduser().resolve()),
        "programs": args.programs,
        "banks": args.banks,
        "velocity": args.velocity,
        "sustain": args.sustain,
        "decay": args.decay,
        "attenuation": bool(args.attenuation),
        "kits": args.kits,
        "keys": args.keys,
        "max_gap": args.max_gap,
        "trim": args.trim,
        "keep_lead": bool(args.keep_lead),
        "keep_whole": bool(args.keep_whole),
        "drums_from": args.drums_from or "",
        "piano_from": args.piano_from or "",
        "piano_program": args.piano_program,
        "piano_keys": args.piano_keys,
        "piano_gain_db": args.piano_gain_db,
    }


def bake(args, src: Path) -> None:
    """Bake the bank, unless an identical one is already there."""
    bank = src / "bank"
    stamp_file = bank / "stamp.json"
    want = stamp_of(args)
    if stamp_file.exists():
        try:
            if json.loads(stamp_file.read_text(encoding="utf-8")) == want:
                print(f"  bank: {bank} is up to date")
                return
        except json.JSONDecodeError:
            pass
    if bank.exists():
        shutil.rmtree(bank)
    cmd = [PY, "tools/sf2_bank.py", "build", args.sf2, "-o", bank,
           "--banks", args.banks, "--velocity", str(args.velocity),
           "--sustain", str(args.sustain), "--decay", str(args.decay),
           "--voice", "../voice.inc.jsw", "--prefix", "bank/"]
    if args.programs:
        cmd += ["--programs", args.programs]
    if args.attenuation:
        cmd += ["--attenuation"]
    if args.kits is not None:
        cmd += ["--kits", str(args.kits)]
    if args.keys:
        cmd += ["--keys", str(args.keys)]
    if args.max_gap:
        cmd += ["--max-gap", str(args.max_gap)]
    if args.trim:
        cmd += ["--trim", str(args.trim)]
    if args.keep_lead:
        cmd += ["--keep-lead"]
    if args.keep_whole:
        cmd += ["--keep-whole"]
    if args.drums_from:
        cmd += ["--drums-from", args.drums_from]
    if args.piano_from:
        cmd += ["--piano-from", args.piano_from, "--piano-program", str(args.piano_program),
                "--piano-gain-db", str(args.piano_gain_db)]
        if args.piano_keys:
            cmd += ["--piano-keys", str(args.piano_keys)]
    run(cmd)
    bank.mkdir(parents=True, exist_ok=True)
    stamp_file.write_text(json.dumps(want, indent=1), encoding="utf-8")


def copy_sources(args, src: Path) -> None:
    """The player itself: every module, the assets, and the song to re-voice."""
    src.mkdir(parents=True, exist_ok=True)
    sources = Path(args.sources)
    for item in sorted(sources.glob(MODULES)):
        shutil.copy(item, src / item.name)
    for name in KEEP:
        target = src / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(sources / name, target)
    song = src / "song"
    if song.exists():
        shutil.rmtree(song)
    shutil.copytree(sources / "song", song)


def reallocate(args, src: Path) -> None:
    """Re-pick every baked note's sample: a slot is a sound *in this bank*."""
    run([PY, "tools/midi_to_fl2.py", "reallocate", src / "song",
         "--bank", src / "bank" / "bank.json", "--prefix", "song/"])


def build(args) -> int:
    out = Path(args.out)
    src = out / "src"
    print(f"edition {out.name} <- {args.sf2}")
    copy_sources(args, src)
    bake(args, src)
    reallocate(args, src)
    project = out.with_suffix(".sb3")
    run([PY, "-m", "jswc", "build", src / "main.jsw", "-o", project])
    size = project.stat().st_size / 1e6
    bank = src / "bank"
    sounds = len(list((bank / "sounds").rglob("*.wav")))
    print(f"  {project}  {size:.1f} MB  ({sounds} sounds)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    b = sub.add_parser("build", help="bake the bank and compile the edition")
    b.add_argument("out", help="the edition's directory, e.g. build/np5_msbasic")
    b.add_argument("--sf2", required=True, help="the sound font to bake")
    b.add_argument("--sources", default="userspace/np5",
                   help="the player's own tree (default: userspace/np5)")
    b.add_argument("--banks", default="0,128", help="sound font banks (default 0,128)")
    b.add_argument("--programs", default=None,
                   help="GM programs to carry, e.g. 0,4,6,11 or 0-15,40,73. "
                        "Left out, the edition carries every program -- hundreds "
                        "of megabytes for a serious font")
    b.add_argument("--velocity", type=int, default=100, help="velocity layer to bake")
    b.add_argument("--sustain", type=float, default=3.0, help="seconds for sustained instruments")
    b.add_argument("--decay", type=float, default=3.0, help="seconds for plucked/percussive ones")
    b.add_argument("--kits", default=None,
                   help="drum kits to carry, by bank 128 program: '0' the standard one,\n"
                        "'0,24,32,48' the four a General MIDI file picks from, 'all'")
    b.add_argument("--keys", type=int, default=0,
                   help="keep at most this many samples per instrument (0 = every zone)")
    b.add_argument("--max-gap", type=float, default=None,
                   help="add samples back until no note is this many semitones\n"
                        "from one (default: the baker's 12)")
    b.add_argument("--trim", type=float, default=0.0,
                   help="cut every baked sample to this many seconds (0 = its own length)")
    b.add_argument("--piano-from", default=None,
                   help="take program 0 from this font instead (a concert piano has a\n"
                        "sample per key, which a 100-instrument GM font cannot carry)")
    b.add_argument("--piano-program", type=int, default=0,
                   help="which program of --piano-from is the piano")
    b.add_argument("--piano-keys", type=int, default=0,
                   help="thin the borrowed piano to this many samples (0 = every zone)")
    b.add_argument("--piano-gain-db", type=float, default=0.0,
                   help="lift the borrowed piano by this many dB at bake time, for a\n"
                        "piano recorded quieter than the bank's own instruments")
    b.add_argument("--drums-from", default=None,
                   help="take the drum kits from this font instead (a kit whose samples\n"
                        "are a sliced performance cannot be verified by name)")
    b.add_argument("--keep-whole", action="store_true",
                   help="keep a whole percussion sample (off: a drum is cut at the end\n"
                        "of its first hit, because a kit slice can hold two)")
    b.add_argument("--keep-lead", action="store_true",
                   help="keep the silent head of a sample (skipped by default: LX5's\n"
                        "have 20-30 ms of it, which is heard as late notes)")
    b.add_argument("--attenuation", action="store_true",
                   help="honour the font's zone levels (off: the fonts here are already\n"
                        "level-matched sample by sample)")
    b.set_defaults(func=build)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
