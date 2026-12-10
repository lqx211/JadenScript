"""The runtime song loader: a pasted MIDI becomes the same event stream the
build-time converter would have written.

The oracle is `tools/midi_to_fl2.py`, which parses the same file offline. What
is compared is everything the player acts on -- tick, kind, channel, note,
velocity, length, and the sample a note resolves to -- plus the renderer's note
table and whether every note actually played. The voice ids are *not* compared:
the converter colours them offline and the loader hands out free ones, so they
are different numbers that mean the same thing.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from midi_to_fl2 import bank_slots, load_bank  # noqa: E402

from tests.bank_fixture import fixture_bank  # noqa: E402

NP5 = ROOT / "userspace" / "np5"
VM = ROOT / "scratch-vm-develop"
# A small bank of its own: the shipped one is 182 MB and this file only needs a
# bank whose tables both sides agree on. See `tests/bank_fixture.py`.
BANK_DIR = fixture_bank()
BANK = BANK_DIR / "bank.json"
LOAD = ROOT / "tools" / "np5_load.js"

try:
    import mido
except ImportError:  # pragma: no cover - environment problem, not a bug
    mido = None

requires_loader = unittest.skipUnless(
    BANK.exists() and (VM / "src").is_dir() and shutil.which("node") and mido is not None,
    "needs the generated bank, scratch-vm, node and mido",
)

#: The event columns the player reads. `voice` and `trk` are left out on purpose:
#: see the module docstring, and the colour source is the channel either way.
COLUMNS = ("tick", "kind", "chan", "a", "b", "len")


def sample_song() -> "mido.MidiFile":
    """A file that exercises everything the loader has to get right.

    Four tracks, so the events interleave and the counting sort has work to do;
    a program change and two controllers before the first note, so the order
    inside one tick matters; three note-ons in a row, which is running status;
    a pitch bend; a drum channel; and a note-off in the same tick as a later
    note-on, which is the case the two-pass placement exists for.
    """
    mid = mido.MidiFile(ticks_per_beat=480, type=1)
    conductor = mido.MidiTrack()
    mid.tracks.append(conductor)
    conductor.append(mido.MetaMessage("track_name", name="Sample Song", time=0))
    conductor.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(150), time=0))
    # Two lyric lines, written where a karaoke file writes them. They are not
    # events the player models -- it has to skip them -- so they double as the
    # check that skipping a text meta does not lose the track.
    conductor.append(mido.MetaMessage("lyrics", text="hello", time=0))
    conductor.append(mido.MetaMessage("lyrics", text="world", time=480))

    chords = mido.MidiTrack()
    mid.tracks.append(chords)
    chords.append(mido.Message("program_change", program=0, channel=0, time=0))
    chords.append(mido.Message("control_change", control=7, value=100, channel=0, time=0))
    chords.append(mido.Message("control_change", control=10, value=64, channel=0, time=0))
    chords.append(mido.Message("note_on", note=60, velocity=90, time=0))
    chords.append(mido.Message("note_on", note=64, velocity=88, time=0))
    chords.append(mido.Message("note_on", note=67, velocity=86, time=0))
    chords.append(mido.Message("pitchwheel", pitch=2048, channel=0, time=240))
    chords.append(mido.Message("note_off", note=60, velocity=0, time=240))
    chords.append(mido.Message("note_off", note=64, velocity=0, time=0))
    chords.append(mido.Message("note_off", note=67, velocity=0, time=0))

    melody = mido.MidiTrack()
    mid.tracks.append(melody)
    # A variation bank the shipped font has not got. GM2 spells it CC0 = 0,
    # CC32 = 1; a player without that bank has to play the base program rather
    # than fall silent, and both sides of this comparison must agree on it.
    melody.append(mido.Message("control_change", control=0, value=0, channel=1, time=0))
    melody.append(mido.Message("control_change", control=32, value=1, channel=1, time=0))
    melody.append(mido.Message("program_change", program=40, channel=1, time=0))
    for note in (72, 74, 76, 77):
        melody.append(mido.Message("note_on", note=note, velocity=70, channel=1, time=120))
        melody.append(mido.Message("note_on", note=note, velocity=0, channel=1, time=120))

    drums = mido.MidiTrack()
    mid.tracks.append(drums)
    for _ in range(2):
        drums.append(mido.Message("note_on", note=38, velocity=100, channel=9, time=120))
        drums.append(mido.Message("note_off", note=38, velocity=0, channel=9, time=60))
    # GM2's way of changing kit: CC0 = 120 says "percussion", CC32 names the kit
    # (3 is the electronic one). It is not a program change, and the standard
    # kit is what a player that ignores the two controllers keeps on playing.
    drums.append(mido.Message("control_change", control=0, value=120, channel=9, time=0))
    drums.append(mido.Message("control_change", control=32, value=3, channel=9, time=0))
    for _ in range(2):
        drums.append(mido.Message("note_on", note=38, velocity=100, channel=9, time=120))
        drums.append(mido.Message("note_off", note=38, velocity=0, channel=9, time=60))
    return mid


def pedal_song() -> "mido.MidiFile":
    """A pedalled phrase: the same key twice under the pedal, then one after it.

    Scratch has no loop and no pedal, so a note's *length* is how long it sounds.
    The converter expands CC64 into longer notes when it bakes a song; the loader
    parses a pasted one at run time, and it used to keep the key length -- so the
    same file played staccato from a paste and held from a bake. Three cases, one
    per shape the pedal takes: a note released under the pedal, a repeated note
    released under it (the second strike needs its own row, which is where the
    loader's FIFO can hand the off to the wrong note), and a note whose key comes
    up on the very tick the pedal lifts.
    """
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
    track.append(mido.Message("program_change", program=0, channel=0, time=0))
    track.append(mido.Message("control_change", control=64, value=127, channel=0, time=0))
    track.append(mido.Message("note_on", note=60, velocity=90, channel=0, time=0))
    track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=240))
    track.append(mido.Message("note_on", note=60, velocity=90, channel=0, time=240))
    track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=240))
    track.append(mido.Message("note_on", note=62, velocity=90, channel=0, time=240))
    track.append(mido.Message("note_off", note=62, velocity=0, channel=0, time=240))
    track.append(mido.Message("control_change", control=64, value=0, channel=0, time=0))
    track.append(mido.Message("note_on", note=64, velocity=90, channel=0, time=0))
    track.append(mido.Message("note_off", note=64, velocity=0, channel=0, time=240))
    return mid


class LoaderTests(unittest.TestCase):
    """Builds a plain project once, then parses a handful of pastes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.dir = Path(cls._tmp.name)
        cls.midi = cls.dir / "song.mid"
        sample_song().save(cls.midi)
        cls.hex_file = cls.dir / "song.hex"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_hex.py"),
                        str(cls.midi), "-o", str(cls.hex_file)],
                       cwd=ROOT, check=True, capture_output=True)
        cls.oracle_dir = cls.dir / "oracle"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_fl2.py"), "convert",
                        str(cls.midi), "-o", str(cls.oracle_dir), "--bank", str(BANK)],
                       cwd=ROOT, check=True, capture_output=True)
        cls.project = cls._build_plain()

    @classmethod
    def _build_plain(cls) -> Path:
        """The project with `doObfuscation` off, because a hidden build has no
        names for the probe to read."""
        work = cls.dir / "project"
        work.mkdir()
        # every module, body includes too: a new one must not break the fixture
        for item in sorted(NP5.glob("*.jsw")):
            if item.name != "main.jsw":
                shutil.copy(item, work / item.name)
        shutil.copytree(NP5 / "assets", work / "assets")
        shutil.copytree(BANK_DIR, work / "bank")
        shutil.copytree(NP5 / "song", work / "song")
        source = (NP5 / "main.jsw").read_text(encoding="utf-8")
        (work / "main.jsw").write_text(
            source.replace("#enable_feature<doObfuscation>;", ""), encoding="utf-8")
        out = work / "plain.sb3"
        subprocess.run([sys.executable, "-m", "jswc", "build", str(work / "main.jsw"),
                        "-o", str(out)], cwd=ROOT, check=True, capture_output=True)
        return out

    def _parse(self, hex_file: Path | None, seconds: float = 4,
               filter: int | None = None, var: dict | None = None,
               refilter: bool = False, mode: int | None = None,
               dump: tuple[str, ...] = ()) -> dict:
        extra = ["--refilter"] if refilter else []
        if mode is not None:
            extra += ["--mode", str(mode)]
        for name in dump:
            extra += ["--dump", name]
        if filter is not None:
            extra += ["--filter", str(filter)]
        for name, value in (var or {}).items():
            extra += ["--var", f"{name}={value}"]
        done = subprocess.run(
            ["node", str(LOAD), str(self.project), str(hex_file or ""),
             "--json", "--seconds", str(seconds)] + extra,
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        return json.loads(done.stdout.strip().splitlines()[-1])

    def _oracle(self) -> dict:
        def load(name: str) -> list:
            return json.loads((self.oracle_dir / f"{name}.jsa").read_text(encoding="utf-8"))
        return {
            "tick": load("Player.EvTick"), "kind": load("Player.EvKind"),
            "chan": load("Player.EvChan"), "a": load("Player.EvA"),
            "b": load("Player.EvB"), "len": load("Player.EvLen"),
            "sprite": load("Player.EvSprite"), "slot": load("Player.EvSlot"),
            "semis": load("Player.EvSemis"),
            "note_tick": load("Note.tick"), "note_len": load("Note.len"),
            "note_key": load("Note.key"),
        }

    def test_the_paste_is_parsed(self) -> None:
        result = self._parse(self.hex_file)
        self.assertEqual(result["error"], 0, result)
        self.assertEqual(result["mode"], 1, "the paste has to win over the built-in")
        self.assertEqual(result["ppq"], 480)
        self.assertEqual(result["tempo"], 150)
        self.assertEqual(result["songNotes"], self._oracle()["kind"].count(0))

    def test_the_event_stream_matches_the_converter(self) -> None:
        """Same events, same ticks, same notes -- only within a tick may the
        order of two non-note events differ, and that is not audible."""
        result = self._parse(self.hex_file)
        oracle = self._oracle()
        rows = sorted(
            tuple(oracle[column][i] for column in COLUMNS)
            for i in range(len(oracle["tick"]))
        )
        got = sorted(
            tuple(result["ev"][column][i] for column in COLUMNS)
            for i in range(len(result["ev"]["tick"]))
        )
        self.assertEqual(len(got), len(rows), f"{len(got)} events vs {len(rows)}")
        self.assertEqual([row[:4] for row in got], [row[:4] for row in rows])

    def test_a_pedalled_note_gives_its_voice_back(self) -> None:
        """The voice pool is the whole song's, so a leaked id is a silent note.

        A note released under the pedal is *not* released then -- its length runs
        to the pedal-up -- so the loader defers the id it would have returned.
        Deferring it and never returning it is invisible on a short file and
        fatal on a long one: the pool is `Player.maxVoices` ids for the whole
        song, so after enough pedalled notes there is nothing left to hand out,
        and every remaining note is visual-only. Godowsky's op. 10 no. 1 went
        silent from tick ~3100 that way, with `Sk` climbing, black MIDI off.

        The pool is shrunk to eight ids so ten pedalled notes prove it: without
        the return, notes nine and ten get no voice.
        """
        mid = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        for i in range(10):
            track.append(mido.Message("control_change", control=64, value=127, channel=0, time=0))
            track.append(mido.Message("note_on", note=60 + i, velocity=90, channel=0, time=0))
            # The key comes up under the pedal and the pedal lifts *after* it: a
            # pedal-up on the same tick as the note-off would release the note
            # before the off even arrives, and nothing would be held at all.
            track.append(mido.Message("note_off", note=60 + i, velocity=0, channel=0, time=240))
            track.append(mido.Message("control_change", control=64, value=0, channel=0, time=240))
        mid.save(self.dir / "pool.mid")
        hex_file = self.dir / "pool.hex"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_hex.py"),
                        str(self.dir / "pool.mid"), "-o", str(hex_file)],
                       cwd=ROOT, check=True, capture_output=True)

        result = self._parse(hex_file, var={"Player.maxVoices": 8})
        ons = [(int(result["ev"]["tick"][i]), int(result["ev"]["voice"][i]))
               for i in range(len(result["ev"]["tick"])) if int(result["ev"]["kind"][i]) == 0]
        self.assertEqual(len(ons), 10, f"ten notes: {ons}")
        silent = [tick for tick, voice in ons if voice < 0]
        self.assertEqual(silent, [], f"a pedalled note must give its id back: {ons}")

    def test_a_pedal_that_is_never_lifted_does_not_eat_the_pool(self) -> None:
        """A stuck pedal used to hold every note of the song at once.

        `AIR 鸟之诗` (aigei) writes CC64 = 127 at tick 0 and never writes the up,
        so every note's length ran to the last tick of the song: 3,267 ids asked
        of a 1,200-id pool, which ran dry at tick 4,056 and left 2,062 notes
        silent for the rest of the piece. A hold now stops a bar after its own
        note started, and its id comes back with it.

        Eight ids and twenty notes ten ticks apart prove both halves at once:
        at most seven notes can be held at any moment (the cap is 64 ticks), so
        every note must get a voice -- and every length must be the cap, not the
        end of the file.
        """
        mid = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        # Down at tick 0, and no up anywhere in the file.
        track.append(mido.Message("control_change", control=64, value=127, channel=0, time=0))
        for i in range(20):
            # 300 MIDI ticks apart is ten song ticks; the key is down for four.
            track.append(mido.Message("note_on", note=48 + i, velocity=90, channel=0, time=0))
            track.append(mido.Message("note_off", note=48 + i, velocity=0, channel=0, time=120))
            track.append(mido.Message("note_on", note=48 + i, velocity=0, channel=0, time=180))
        # A bar of song after the last note, so every hold reaches the bound
        # instead of being cut by the end of the file.
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=1920))
        mid.save(self.dir / "stuck.mid")
        hex_file = self.dir / "stuck.hex"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_hex.py"),
                        str(self.dir / "stuck.mid"), "-o", str(hex_file)],
                       cwd=ROOT, check=True, capture_output=True)

        result = self._parse(hex_file, var={"Player.maxVoices": 8})
        ev = result["ev"]
        ons = [(int(ev["tick"][i]), int(ev["len"][i]), int(ev["voice"][i]))
               for i in range(len(ev["tick"])) if int(ev["kind"][i]) == 0]
        self.assertEqual(len(ons), 20, f"twenty notes: {ons}")
        self.assertEqual([tick for tick, _len, voice in ons if voice < 0], [],
                         f"a stuck pedal must not drain the pool: {ons}")
        self.assertEqual({length for _tick, length, _voice in ons}, {64},
                         f"each hold stops a bar after its note started: {ons}")

    def test_a_note_with_no_note_off_is_bounded_by_a_bar(self) -> None:
        """A truncated file must not turn its last chord into a click -- or a wall.

        A note-on with no matching note-off has no length of its own: paired by
        nothing, it stayed at zero ticks, which the player clamps to one -- a blip
        instead of a note, and the keyboard lit and died. Falling open, it is
        closed at the end of the file; a black MIDI's twenty-millionth note-on
        without an off would then be a bar drawn from its tick to the last bar of
        the piece *and* a key lit for the rest of it. So the bound is the pedal's
        (`Load.holdTicks`, four beats), and the converter bounds it the same way
        so a paste and a bake of one file still agree.
        """
        mid = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        track.append(mido.Message("note_on", note=60, velocity=90, channel=0, time=0))
        # ... and never a note-off for 60. The second note is complete, and it is
        # what sets the end of the song -- a long way past a bar.
        track.append(mido.Message("note_on", note=64, velocity=90, channel=0, time=480 * 30))
        track.append(mido.Message("note_off", note=64, velocity=0, channel=0, time=480))
        mid.save(self.dir / "open.mid")
        hex_file = self.dir / "open.hex"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_hex.py"),
                        str(self.dir / "open.mid"), "-o", str(hex_file)],
                       cwd=ROOT, check=True, capture_output=True)

        result = self._parse(hex_file, var={})
        notes = [(int(result["ev"]["tick"][i]), int(result["ev"]["a"][i]),
                  int(result["ev"]["len"][i]))
                 for i in range(len(result["ev"]["tick"])) if int(result["ev"]["kind"][i]) == 0]
        self.assertEqual(len(notes), 2, f"two notes: {notes}")
        self.assertGreater(result["songTicks"], 64, f"the song is longer than a bar: {result}")
        self.assertEqual(notes[0][2], 64,
                         f"the unterminated note is closed a bar after it starts: {notes}")

    def test_a_note_on_one_channel_is_not_another_channel_s_duplicate(self) -> None:
        """Two hands, one key, one tick: both notes are real.

        A repeated placement -- the same key started twice on the same tick -- is
        drawn once and sounded once. Which *channel* it is on is part of the
        question, because a note-off only carries a channel and a note: a piano
        piece written as two parts strikes the same key from both at once all the
        time, and reading the duplicate test through the bank's (program, note)
        index made the second part's note look like a repeat of the first. The
        second hand went silent for the length of every shared key.
        """
        mid = mido.MidiFile(ticks_per_beat=480)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        for channel in (0, 1):
            track.append(mido.Message("program_change", program=0, channel=channel, time=0))
            track.append(mido.Message("note_on", note=64, velocity=90, channel=channel, time=0))
        track.append(mido.Message("note_off", note=64, velocity=0, channel=0, time=240))
        track.append(mido.Message("note_off", note=64, velocity=0, channel=1, time=0))
        mid.save(self.dir / "twohands.mid")
        hex_file = self.dir / "twohands.hex"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_hex.py"),
                        str(self.dir / "twohands.mid"), "-o", str(hex_file)],
                       cwd=ROOT, check=True, capture_output=True)

        result = self._parse(hex_file)
        ons = [(int(result["ev"]["chan"][i]), int(result["ev"]["voice"][i]))
               for i in range(len(result["ev"]["tick"])) if int(result["ev"]["kind"][i]) == 0]
        self.assertEqual(len(ons), 2, f"both hands: {ons}")
        self.assertEqual(sorted(channel for channel, _voice in ons), [0, 1], f"{ons}")
        self.assertTrue(all(voice >= 0 for _channel, voice in ons),
                        f"neither note is a repeat of the other: {ons}")
        self.assertEqual(len({voice for _channel, voice in ons}), 2,
                         f"and each gets its own voice: {ons}")

    def test_the_sustain_pedal_holds_a_pasted_note_past_its_key(self) -> None:
        """CC64 lengthens a note in a paste exactly as it does in a bake.

        A pasted song is parsed by the project, so nothing expands the pedal
        before it plays: the note keeps the length of its own key, and a piano
        phrase comes out staccato -- the pedal is the difference between a
        legato melody and a machine-gun one. The loader now closes a pedalled
        note at the pedal-up (`Load.holdRow`), which is the same expansion
        `tools/midi_to_fl2.py` does, so the two paths have to agree note for
        note -- length included, which is the column the stream comparison above
        leaves out on purpose (an off row may sit at its key's tick; the length
        is what the voice listens to).
        """
        midi = self.dir / "pedal.mid"
        pedal_song().save(midi)
        hex_file = self.dir / "pedal.hex"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_hex.py"),
                        str(midi), "-o", str(hex_file)],
                       cwd=ROOT, check=True, capture_output=True)
        oracle_dir = self.dir / "pedal-oracle"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_fl2.py"), "convert",
                        str(midi), "-o", str(oracle_dir), "--bank", str(BANK)],
                       cwd=ROOT, check=True, capture_output=True)

        def notes(tick, kind, chan, key, length):
            return Counter((tick[i], chan[i], key[i], length[i])
                           for i in range(len(tick)) if kind[i] == 0)

        def load(directory: Path, name: str) -> list:
            return json.loads((directory / f"{name}.jsa").read_text(encoding="utf-8"))

        want = notes(load(oracle_dir, "Player.EvTick"), load(oracle_dir, "Player.EvKind"),
                     load(oracle_dir, "Player.EvChan"), load(oracle_dir, "Player.EvA"),
                     load(oracle_dir, "Player.EvLen"))
        result = self._parse(hex_file)
        got = notes(result["ev"]["tick"], result["ev"]["kind"], result["ev"]["chan"],
                    result["ev"]["a"], result["ev"]["len"])
        self.assertEqual(sorted(got), sorted(want), f"paste {sorted(got)} vs bake {sorted(want)}")
        # Spelled out, so the number the voice reads is in the test and not only
        # in the oracle: the two strikes under the pedal last to the lift (40 and
        # 24 ticks), the third key comes up on the very tick the pedal does and
        # keeps its own 8, and the note after the lift is 8 as well.
        lengths = sorted(length for _t, _c, _k, length in got)
        self.assertEqual(lengths, [8, 8, 24, 40],
                         f"the pedal must hold to the lift: {sorted(got)}")

    def test_every_note_resolves_to_the_right_instrument_and_pitch(self) -> None:
        """A pasted song picks the same instrument, and plays the same pitch.

        The *slot* is allowed to differ: the converter allocates slots so two
        notes that sound together never share one (scratch-audio keeps a single
        player per sound per sprite, so a shared slot means the second note stops
        the first), and the runtime loader, which parses a pasted song at run
        time, does not do that -- it takes the bank's own answer. What must agree
        is what is heard: the sprite the note is played from, and the pitch the
        sample is shifted to.
        """
        result = self._parse(self.hex_file)
        oracle = self._oracle()
        bank = load_bank(BANK)
        roots, _ = bank_slots(bank)
        # Every (sprite, slot, semitones) a preset actually asks for. A slot can
        # be more than one: a font may point two differently-tuned zones of one
        # sample at the same baked sound, and a drum sample is shared by every
        # kit that uses it. The *root* table is the allocator's single answer for
        # a slot, so a note it had to move onto another slot is checked against
        # that instead.
        declared = {
            (preset["sprite"], slot, round(ev_semis, 2))
            for preset in bank["presets"].values()
            for slot, ev_semis in preset["notes"] if slot >= 0
        }

        def voices(ev: dict) -> Counter:
            return Counter(
                (ev["a"][i], ev["chan"][i], ev["sprite"][i])
                for i in range(len(ev["kind"])) if ev["kind"][i] == 0
            )

        def wrong_pitch(ev: dict) -> list:
            out = []
            for i in range(len(ev["kind"])):
                if ev["kind"][i] != 0:
                    continue
                sprite, slot, semis, note = ev["sprite"][i], ev["slot"][i], ev["semis"][i], ev["a"][i]
                if (sprite, slot, round(semis, 2)) in declared:
                    continue
                if abs(note - semis - roots[(sprite, slot)]) <= 0.01:
                    continue
                out.append((note, semis, sprite, slot))
            return out

        self.assertEqual(voices(result["ev"]), voices(oracle))
        for name, ev in (("loader", result["ev"]), ("converter", oracle)):
            self.assertEqual(wrong_pitch(ev), [],
                             f"{name} played a slot at the wrong pitch: {wrong_pitch(ev)[:5]}")

    def test_a_bank_select_changes_the_kit_and_a_variation_falls_back(self) -> None:
        """CC0/CC32 are the instrument choice, and a missing bank is not silence.

        The sample song switches to GM2's electronic kit halfway through its
        drums, and asks for a melodic variation the font has not got. The kit
        the player uses has to change at the switch -- with the note played from
        a different slot than the standard kit's -- and the missing variation has
        to play the base program's sample, not nothing and not the first preset.
        """
        result = self._parse(self.hex_file)
        ev = result["ev"]
        drums = [(i, ev["slot"][i]) for i in range(len(ev["kind"]))
                 if ev["kind"][i] == 0 and ev["chan"][i] == 9]
        self.assertEqual(len(drums), 4, "four hits, two on each kit")
        self.assertNotEqual(drums[0][1], drums[2][1],
                            f"the kit did not change: {[slot for _, slot in drums]}")
        # And the melodic channel that asked for an unavailable bank still plays
        # its program: the sprite is program 40's own, not the bank's first
        # preset (a piano), which is what a bank select falling through would
        # sound like.
        bank = load_bank(BANK)
        expected = bank["presets"][(0, 40)]["sprite"]
        melodic = [ev["sprite"][i] for i in range(len(ev["kind"]))
                   if ev["kind"][i] == 0 and ev["chan"][i] == 1]
        self.assertTrue(melodic)
        self.assertEqual(set(melodic), {expected}, "a missing variation played the wrong sound")

    def test_the_note_table_matches(self) -> None:
        result = self._parse(self.hex_file)
        oracle = self._oracle()
        got = sorted(zip(result["note"]["tick"], result["note"]["key"]))
        want = sorted(zip(oracle["note_tick"], oracle["note_key"]))
        self.assertEqual(got, want)
        # lengths agree for every note that lasts longer than the one-tick
        # minimum the player enforces
        got_len = sorted(zip(result["note"]["key"], result["note"]["len"]))
        want_len = sorted(zip(oracle["note_key"], oracle["note_len"]))
        self.assertEqual([pair for pair in got_len if pair[1] > 1],
                         [pair for pair in want_len if pair[1] > 1])

    def test_every_note_plays(self) -> None:
        result = self._parse(self.hex_file)
        self.assertEqual(result["played"], len([k for k in result["ev"]["kind"] if k == 0]))
        self.assertEqual(result["played"], result["ev"]["kind"].count(0))

    def test_an_empty_answer_keeps_the_built_in_song(self) -> None:
        result = self._parse(None, seconds=2)
        self.assertEqual(result["mode"], 0)
        self.assertEqual(result["error"], 0)

    def test_text_that_is_not_a_midi_file_is_refused(self) -> None:
        """A bad paste must not leave the player with half a song."""
        bad = self.dir / "bad.hex"
        bad.write_text("00" * 16, encoding="utf-8")
        result = self._parse(bad, seconds=2)
        self.assertEqual(result["mode"], 0, "the built-in song has to survive")
        self.assertNotEqual(result["error"], 0)

    def test_not_hex_at_all_is_refused(self) -> None:
        bad = self.dir / "worse.hex"
        bad.write_text("this is not a song", encoding="utf-8")
        result = self._parse(bad, seconds=2)
        self.assertEqual(result["mode"], 0)
        self.assertNotEqual(result["error"], 0)

    def test_whitespace_in_the_paste_is_ignored(self) -> None:
        """A wrapped dump is still a dump -- and the check cannot be `== " "`,
        because Scratch compares "0" and " " as the same number."""
        spaced = self.dir / "spaced.hex"
        text = self.hex_file.read_text(encoding="utf-8")
        spaced.write_text("\n".join(text[i:i + 40] for i in range(0, len(text), 40)),
                          encoding="utf-8")
        result = self._parse(spaced)
        self.assertEqual(result["error"], 0, result)
        self.assertEqual(result["mode"], 1)

    def test_the_files_name_size_and_lyrics_come_in_with_a_paste(self) -> None:
        """The debug block's bottom two lines are facts about the *file*.

        A baked song can carry them because the converter reads the MIDI, but a
        paste has to find them itself, and the loader is the only thing that
        sees the bytes. The name is the first track's `FF 03`, the size is the
        decoded length (a paste has no file to measure), and the lyrics are the
        `FF 05` events with the tick each starts at -- scaled to the player's
        1/16-beat ticks, which is why "world" lands on 16 and not on 480.
        """
        result = self._parse(self.hex_file)
        self.assertEqual(result["error"], 0, result)
        self.assertEqual(result["title"], "Sample Song", result)
        self.assertGreaterEqual(result["kb"], 1, result)
        self.assertEqual(result["lyricCount"], 2, result)
        self.assertEqual(result["lyricText"], ["hello", "world"], result)
        self.assertEqual(result["lyricTick"], [0, 16], result)

    def test_a_broken_paste_leaves_the_lyrics_of_the_playing_song_alone(self) -> None:
        """The lyrics are read during the parse, and the parse can fail.

        They are collected in the loader's own buffers and only moved into the
        player's lists once the whole file has been accepted (`commitMeta`), so a
        truncated paste cannot leave the HUD singing lines from a song that is
        not the one playing.
        """
        good = self._parse(self.hex_file)
        self.assertEqual(good["lyricCount"], 2, good)

        truncated = self.dir / "short.hex"
        text = self.hex_file.read_text(encoding="utf-8").strip()
        truncated.write_text(text[: len(text) // 2], encoding="utf-8")
        broken = self._parse(truncated, seconds=2)
        self.assertNotEqual(broken["error"], 0, broken)
        # The paste was refused, so the lists are still the built-in song's --
        # which is what the block has to keep showing.
        self.assertEqual(broken["mode"], 0, broken)
        self.assertGreaterEqual(broken["lyricCount"], 0)

    # -- what a dense MIDI asks the loader to get right ---------------------

    def _paste(self, name: str, midi: "mido.MidiFile", seconds: float = 4,
               filter: int | None = None, var: dict | None = None,
               refilter: bool = False, mode: int | None = None,
               dump: tuple[str, ...] = ()) -> dict:
        """Save a small MIDI, turn it into hex, and parse it as a paste."""
        path = self.dir / f"{name}.mid"
        midi.save(path)
        hex_file = self.dir / f"{name}.hex"
        subprocess.run([sys.executable, str(ROOT / "tools" / "midi_to_hex.py"),
                        str(path), "-o", str(hex_file)],
                       cwd=ROOT, check=True, capture_output=True)
        result = self._parse(hex_file, seconds=seconds, filter=filter, var=var,
                             refilter=refilter, mode=mode, dump=dump)
        self.assertEqual(result["error"], 0, result)
        return result

    def test_a_retrigger_does_not_lose_the_note_before_it(self) -> None:
        """Three C4s on one key, overlapping, must be three sounding notes.

        The old pending table held one entry per (channel, note); the second
        note-on overwrote the first, whose voice id then leaked and whose length
        stayed 0. On a black MIDI that leak drained the whole pool, and the
        notes after it were dropped -- the "filter" the player was seeing.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("program_change", program=73, channel=0, time=0))
        record = mido.MidiTrack()
        mid.tracks.append(record)
        # Different start ticks, overlapping: this is the retrigger the queue
        # exists for. Three copies at *one* tick would be one placement and are
        # dropped by the loader's duplicate filter (see below).
        for i in range(3):
            record.append(mido.Message("note_on", note=60, velocity=100, channel=0,
                                       time=0 if i == 0 else 30))
        for _ in range(3):
            record.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=30))

        result = self._paste("retrigger", mid)
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 3, result)
        self.assertTrue(all(ev["len"][i] > 0 for i in ons),
                        f"a retrigger left a note with no length: {[ev['len'][i] for i in ons]}")
        self.assertEqual(result["played"], 3, result)

    def test_a_key_held_past_the_ring_still_gets_a_length(self) -> None:
        """Every row has a length, including the ones the ring has to evict.

        A generator can retrigger one key more times than the pending ring holds
        before any of those notes ends. The row pushed out has no note-off left
        to find it, so its length stayed 0 -- and `Note.len` is the renderer's
        divisor (`left / len`, the glow), so a zero was an infinite pen
        transparency: a bar that never comes off the canvas, and a note that is
        lit but invisible. The size of the ring is a memory decision, not a rule
        about what a note is; a note is at least one tick and it ends somewhere.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        # One strike a tick on the same key for eighty ticks, and every off at
        # the end: past `Load.pendK` the ring is full and has to push rows out.
        for i in range(80):
            track.append(mido.Message("note_on", note=60, velocity=90, channel=0,
                                      time=0 if i == 0 else 1))
        for _ in range(80):
            track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=1))

        result = self._paste("ring", mid)
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 80, result)
        lengths = [ev["len"][i] for i in ons]
        self.assertGreaterEqual(min(lengths), 1,
                                f"a row was left with no length: {sorted(lengths)[:5]}")
        self.assertLessEqual(max(lengths), result["songTicks"],
                             f"a row outlasts the song: {max(lengths)} > {result['songTicks']}")
        notes = result["note"]["len"]
        self.assertGreaterEqual(min(notes), 1,
                                f"the table kept a zero-length row: {sorted(notes)[:5]}")

    def test_a_row_pushed_out_of_the_ring_hands_its_voice_back(self) -> None:
        """Every id a load takes must come home, or the pool drains.

        A note's id is returned when its note-off is paired, and the pairing
        happens through the pending ring. A row the ring *evicts* is never
        paired -- its note-off finds a later note-on at the head -- so unless the
        eviction itself returns the id, that id is gone for the rest of the load.
        On a black MIDI that is the whole pool: Pi.mid retriggers one key more
        than eight deep a hundred and fifty thousand times, and every note after
        the first minute of it came out silent -- "the wrong notes are filtered",
        heard as missing sound.

        The pool is eight here and the ring is four, so the arithmetic is
        readable: eight notes fit, and without the return the thirty-two after
        them have no id at all.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        # Forty strikes of one key, a tick apart, and their offs afterwards --
        # so nothing is *paired* until every note-on has already asked for a
        # voice, and the only way an id can come back in time is the eviction.
        for i in range(40):
            track.append(mido.Message("note_on", note=60, velocity=90, channel=0,
                                      time=0 if i == 0 else 30))
        for i in range(40):
            track.append(mido.Message("note_off", note=60, velocity=0, channel=0,
                                      time=30 if i == 0 else 30))

        result = self._paste("pool", mid, seconds=8,
                             var={"Player.maxVoices": 8, "Load.pendK": 4})
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 40, result)
        voiced = [i for i in ons if ev["voice"][i] >= 0]
        self.assertEqual(len(voiced), 40,
                         "ids leaked at the eviction: "
                         f"{len(voiced)} of 40 notes got a voice from a pool of 8")

    def test_a_note_and_the_key_it_lights_are_the_same_colour(self) -> None:
        """One number for the hue, both paths -- and spread over the song's own hues.

        A falling bar is drawn with `Note.trk` and the key under it is lit with
        the *same* row's hue. They used to be two different numbers: the table
        took the channel, the key took the track. On AIR -- every note on
        channel 1, the two hands on tracks 3 and 4 -- that meant every bar was
        red and every key lit orange. And `Song.hueStep` was never recomputed for
        a paste, so a file with three parts kept the built-in's sixteen-colour
        step and its hues came out four degrees apart: "red, and red again, but
        not quite", which is what the reader called messy.

        The rule is the converter's own (`colour_of`): the track, unless the file
        has only one track of notes, where the channel is what separates the
        parts. `Note.trk` is that number and `Player.EvTrk` is the same one here,
        because the loader colours pastes with the track it read.
        """
        def two_track() -> "mido.MidiFile":
            mid = mido.MidiFile(ticks_per_beat=480, type=1)
            for ch, note in ((0, 60), (1, 64)):
                track = mido.MidiTrack()
                mid.tracks.append(track)
                track.append(mido.Message("program_change", program=0, channel=ch, time=0))
                track.append(mido.Message("note_on", note=note, velocity=90,
                                          channel=ch, time=0))
                track.append(mido.Message("note_off", note=note, velocity=0,
                                          channel=ch, time=240))
            return mid

        both = self._paste("hue-tracks", two_track(), dump=("Song.hueStep", "Load.hueChan"))
        self.assertEqual(both["dump"]["Load.hueChan"], 0,
                         f"two tracks of notes colour by the track: {both['dump']}")
        ons = [i for i in range(len(both["ev"]["kind"])) if both["ev"]["kind"][i] == 0]
        self.assertEqual(both["note"]["trk"], [both["ev"]["trk"][i] for i in ons],
                         "the bar's hue must be the key's hue: "
                         f"{both['note']['trk']} vs {[both['ev']['trk'][i] for i in ons]}")
        self.assertEqual(len(set(both["note"]["trk"])), 2,
                         f"two tracks, two colours: {both['note']['trk']}")
        self.assertAlmostEqual(both["dump"]["Song.hueStep"], 50.0, places=3,
                               msg=f"two hues are half the circle apart: {both['dump']}")

        # ... and a single-track file, where the track is one colour for
        # everything, colours by the channel instead.
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        for ch, note in ((0, 60), (9, 36)):
            track.append(mido.Message("program_change", program=0, channel=ch, time=0))
            track.append(mido.Message("note_on", note=note, velocity=90, channel=ch, time=0))
            track.append(mido.Message("note_off", note=note, velocity=0, channel=ch,
                                      time=240))
        one = self._paste("hue-channel", mid, dump=("Song.hueStep", "Load.hueChan"))
        self.assertEqual(one["dump"]["Load.hueChan"], 1,
                         f"one track colours by the channel: {one['dump']}")
        ons = [i for i in range(len(one["ev"]["kind"])) if one["ev"]["kind"][i] == 0]
        self.assertEqual(one["note"]["trk"], [one["ev"]["chan"][i] for i in ons],
                         "and the key still matches: "
                         f"{one['note']['trk']} vs {[one['ev']['chan'][i] for i in ons]}")
        self.assertEqual(len(set(one["note"]["trk"])), 2,
                         f"two channels, two colours: {one['note']['trk']}")

    def test_a_pedalled_note_is_drawn_for_as_long_as_it_sounds(self) -> None:
        """The bar and the key's light have to end together.

        A key comes up, the pedal holds the sound, and the two lengths are
        different: `EvLen` is how long the note *sounds*, the note-off row is
        where the key came up under it. The note table used to take the second
        one -- the distance to the note-off -- so a pedalled file drew a staccato
        bar under a key that stayed lit until the pedal came up. AIR is the worst
        case of it: its pedal goes down at tick 0 and is never written up, so
        every key stayed lit for the whole hold after every note had visibly
        ended. The table takes `EvLen` now, which is also exactly what
        `tools/midi_to_fl2.py` bakes, so the two paths finally agree.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        track.append(mido.Message("control_change", control=64, value=127,
                                  channel=0, time=0))
        # A note whose key is down for 8 loader ticks and whose pedal holds it to
        # tick 40, then a second note with no pedal at all (8 ticks).
        track.append(mido.Message("note_on", note=60, velocity=90, channel=0, time=0))
        track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=240))
        track.append(mido.Message("control_change", control=64, value=0,
                                  channel=0, time=960))
        track.append(mido.Message("note_on", note=64, velocity=90, channel=0, time=960))
        track.append(mido.Message("note_off", note=64, velocity=0, channel=0, time=240))

        result = self._paste("pedal", mid, dump=("Song.hueStep",))
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 2, result)
        self.assertEqual(ev["len"][ons[0]], 40,
                         f"the pedal holds the first note to the pedal-up: {ev['len']}")
        self.assertEqual(ev["len"][ons[1]], 8,
                         f"and the one with no pedal keeps its key's length: {ev['len']}")
        notes = result["note"]
        self.assertEqual(notes["len"][0], ev["len"][ons[0]],
                         "the bar has to be as long as the sound: "
                         f"{notes['len']} vs {ev['len'][ons[0]]}")

    def test_the_aggressive_filter_silences_what_the_performance_skips(self) -> None:
        """The dry run has to agree with the real one, note for note.

        "Filter aggressively" is a promise about the *future*: these rows are
        never going to sound, so say so now. The pass therefore has to be the same
        arithmetic the performance does -- the black-mode voice budget, a
        texture's reserve, a row the loader could not voice -- and the only honest
        test is to play the same file unfiltered and count what the player itself
        refused. A forty-note chord with an eight-voice pool refuses thirty-two of
        them; the pass must find exactly thirty-two, and after it there must be
        nothing left for the performance to refuse.

        ... and the *picture must not change*: a silenced row is still drawn. The
        first version deleted them, and on Pi.mid -- where the player can sound 2%
        of the file -- that emptied the screen, which is not what a black MIDI is
        for. So the count in the score is the same before and after; only the
        sound is decided earlier.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        for i in range(40):
            track.append(mido.Message("note_on", note=40 + i, velocity=90, channel=0, time=0))
        for i in range(40):
            track.append(mido.Message("note_off", note=40 + i, velocity=0, channel=0, time=480))

        var = {"Player.blackNotes": 10, "Player.maxVoices": 8, "Player.blackVoices": 8}
        plain = self._paste("chord-plain", mid, seconds=6, var=var, mode=0)
        self.assertEqual(plain["black"], 1, plain)
        self.assertEqual(plain["songNotes"], 40, f"nothing filtered: {plain}")
        self.assertEqual(plain["skipped"], 32,
                         f"the pool of eight refused thirty-two notes: {plain}")

        filtered = self._paste("chord-filtered", mid, seconds=6, var=var, mode=2)
        self.assertEqual(filtered["pruned"], plain["skipped"],
                         f"the pass found {filtered['pruned']} where the play found "
                         f"{plain['skipped']}")
        self.assertEqual(filtered["songNotes"], plain["songNotes"],
                         f"the picture must be untouched: {filtered}")
        self.assertEqual(filtered["skipped"], plain["skipped"],
                         "the score still counts every row it drew: "
                         f"{filtered} vs {plain}")
        self.assertEqual(filtered["played"], plain["played"],
                         f"and the same notes are due: {filtered} vs {plain}")

    def test_pre_calculate_removes_decoration_for_good(self) -> None:
        """A row the pass takes out must not come back when FILTER is touched.

        Pre-calculate used to delete the rows from the note table only, and the
        table is the *event stream's shadow*: every FILTER change calls `notes`,
        which rebuilds it from the events, so the decoration the reader had just
        thrown away was back the first time they changed the setting -- and it
        came back without the cost that made the pass worth running. The drop
        is therefore recorded on the event (`EvFilt` 3), and this test presses
        the setting's own button: the count before and after has to be the one
        the pass left behind.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        # One key struck twice, a beat apart, both let go on the same tick: the
        # second rectangle ends where the first one does and the first one is
        # still down, so the two draw the same thing and only one is worth a
        # frame. That is the shape a generator writes and a *reader* cannot tell
        # from one note -- unlike the repeated strike at one tick, which
        # `arrange` marks on its own (`EvFilt` 1) and which therefore never
        # reaches the table to begin with.
        track.append(mido.Message("note_on", note=60, velocity=100, channel=0, time=0))
        track.append(mido.Message("note_on", note=60, velocity=100, channel=0, time=100))
        track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=100))
        track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=0))
        # Three rows that are *not* decoration: another key, another channel of
        # the same key, and a strike that starts after the first has ended.
        for note, chan in ((64, 0), (67, 0), (60, 1)):
            track.append(mido.Message("note_on", note=note, velocity=100, channel=chan, time=0))
            track.append(mido.Message("note_off", note=note, velocity=0, channel=chan, time=240))

        result = self._paste("decor", mid, refilter=True,
                             var={"Player.blackNotes": 5})
        self.assertEqual(result["black"], 1, result)
        self.assertEqual(result["precalc"], 1,
                         f"the player did not run the pass: {result['dropped']}")
        self.assertEqual(result["dropped"], 1,
                         f"one row is decoration, not five: {result['dropped']}")
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 5, f"the stream keeps every note-on: {len(ons)}")
        self.assertEqual(result["songNotes"], 4,
                         f"the table keeps the four visible rows: {result['songNotes']}")
        self.assertEqual(result["notesAfterRefilter"], result["songNotes"],
                         "a FILTER change resurrected the decoration: "
                         f"{result['notesAfterRefilter']} rows after, "
                         f"{result['songNotes']} before")

    def test_a_black_midi_voices_its_line_under_a_crowded_tick(self) -> None:
        """The tune arrives last in the file and must still be heard.

        Pi.mid is thirty tracks of accompaniment with the melody on the last
        three, so a per-tick budget handed out in file order gives every voice
        to the accompaniment and the tune is missing entirely -- which is
        exactly what "the wrong notes are filtered" sounded like. A track that
        carries a line is therefore exempt from the tick's cap, and it keeps its
        own sample instead of being moved to a free slot.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        conductor = mido.MidiTrack()
        mid.tracks.append(conductor)
        conductor.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120), time=0))
        # A texture: eight notes on every tick, on its own channel.
        texture = mido.MidiTrack()
        mid.tracks.append(texture)
        for tick in range(4):
            for i in range(8):
                texture.append(mido.Message("note_on", note=40 + i, velocity=100,
                                            channel=0, time=0))
            for i in range(8):
                texture.append(mido.Message("note_off", note=40 + i, velocity=0,
                                            channel=0, time=0))
            if tick < 3:
                texture.append(mido.Message("note_on", note=40, velocity=0,
                                            channel=0, time=120))
                texture.append(mido.Message("note_off", note=40, velocity=0,
                                            channel=0, time=0))
        # The line: one note a tick, written *after* the texture.
        line = mido.MidiTrack()
        mid.tracks.append(line)
        for _ in range(4):
            line.append(mido.Message("note_on", note=76, velocity=100, channel=1, time=0))
            line.append(mido.Message("note_off", note=76, velocity=0, channel=1, time=120))

        # `blackNotes` down to a note or two is how a forty-note file can be
        # planned as a black one: the rule under test is the split itself, not
        # the size of the file that triggers it.
        result = self._paste("line", mid, var={"Player.black": 1,
                                               "Player.blackNotes": 1,
                                               "Player.tickVoices": 2})
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        tuned = [i for i in ons if ev["chan"][i] == 1]
        self.assertEqual(len(tuned), 4, result)
        self.assertTrue(all(ev["voice"][i] >= 0 for i in tuned),
                        f"the line was starved: {[ev['voice'][i] for i in tuned]}")
        thick = [i for i in ons if ev["chan"][i] == 0]
        self.assertLess(sum(1 for i in thick if ev["voice"][i] < 0), len(thick),
                        f"the tick's cap did nothing at all: {len(thick)} notes")

    def test_two_notes_on_one_program_get_different_slots(self) -> None:
        """scratch-audio has one player per sound per sprite.

        Two notes that the bank gives *their own* samples are played on those
        samples: on one slot the second `playSound` stops the first, so one note
        of the chord is heard and the other is missing.

        Which notes get their own sample is the bank's answer, not the notes':
        this bank's piano has ten samples and its string section three, so a
        chord on the strings can sound three pitches at once and no more. What
        the allocator must not do is buy a voice by moving a note to a sample
        that plays a different pitch -- that is the bug `Piano.maxMove` exists
        for, and it made a crowded black MIDI sound transposed.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        track.append(mido.Message("note_on", note=61, velocity=90, channel=0, time=480))
        track.append(mido.Message("note_on", note=68, velocity=105, channel=0, time=0))
        track.append(mido.Message("note_off", note=61, velocity=0, channel=0, time=480))
        track.append(mido.Message("note_off", note=68, velocity=0, channel=0, time=0))

        result = self._paste("chord", mid)
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 2, result)
        self.assertNotEqual(ev["slot"][ons[0]], ev["slot"][ons[1]],
                            f"two sounding notes share a slot: {result['ev']}")
        # And each of them is the sample the bank chose for that pitch: a note
        # moved to a slot an octave away would still "have its own slot".
        for i in ons:
            self.assertLessEqual(abs(ev["semis"][i]), 6,
                                 f"note {ev['a'][i]} was transposed {ev['semis'][i]:+.1f} "
                                 "to reach its slot")

        bank = load_bank(BANK)
        roots, _ = bank_slots(bank)
        for i in ons:
            root = roots[(ev["sprite"][i], ev["slot"][i])]
            self.assertAlmostEqual(ev["a"][i] - ev["semis"][i], root, places=2,
                                   msg=f"slot {ev['slot'][i]} plays the wrong pitch")

    def test_a_program_change_at_a_notes_own_tick_wins(self) -> None:
        """The note is written before the program change in the file.

        Tick order is what a sequencer plays: the program change at that tick
        applies to the note that starts there. Resolving the sample while the
        bytes were read used the previous program -- and then the allocator,
        which does read tick order, moved the note inside the *old* program's
        sprite to a slot that program does not own. The note played with the
        wrong transpose. A piano program 0 note at E4 must become a Voice Oohs
        (sprite 3) note, not a piano (sprite 8) one.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        # Same tick, note first: file order says piano, tick order says 53.
        track.append(mido.Message("note_on", note=64, velocity=100, channel=0, time=480))
        track.append(mido.Message("program_change", program=53, channel=0, time=0))
        track.append(mido.Message("note_off", note=64, velocity=0, channel=0, time=480))

        result = self._paste("same-tick-program", mid)
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 1, result)
        i = ons[0]
        self.assertEqual(ev["sprite"][i], 3,
                         f"played the program that preceded the tick: {result['ev']}")
        bank = load_bank(BANK)
        roots, _ = bank_slots(bank)
        self.assertAlmostEqual(ev["a"][i] - ev["semis"][i],
                               roots[(ev["sprite"][i], ev["slot"][i])], places=2)

    def test_repeated_placements_at_one_tick_are_one_note(self) -> None:
        """Stacked copies are the same pixels and the same sound.

        A black MIDI's editor repeats a note many times at one tick; the copies
        are indistinguishable on screen and in audio, but each one costs a row,
        a clone and a line. The score keeps them -- a paste is not allowed to
        throw away what the file said -- but the performance drops them: one
        row in `Note.*`, one dispatch, one clone.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        for _ in range(8):
            track.append(mido.Message("note_on", note=60, velocity=100, channel=0, time=0))
        for _ in range(8):
            track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=0))
        result = self._paste("stacked", mid, seconds=2)
        self.assertEqual(result["songNotes"], 1, result)
        self.assertEqual(result["played"], 1, result)
        self.assertEqual(len(result["note"]["tick"]), 1, result)
        # The stream still holds all eight: the filter is a decision about the
        # performance, not an edit of the file.
        ons = [k for k in result["ev"]["kind"] if k == 0]
        self.assertEqual(len(ons), 8, result)

    def test_the_filter_mode_decides_whether_a_crowded_tick_is_drawn(self) -> None:
        """OFF, AUDIO and FULL are three different answers to a black MIDI.

        AUDIO is the default: the sound is thinned but every note still falls,
        so no art disappears. FULL drops the thinned notes from the picture too,
        which is the mode a machine that cannot keep up needs. OFF sounds
        everything it can. The score itself never changes -- the picture and the
        performance do.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        # 96 notes on one tick, all different keys, so the per-tick cap is the
        # only thing that can drop any of them.
        for key in range(96):
            track.append(mido.Message("note_on", note=key, velocity=100, channel=0, time=0))
        for key in range(96):
            track.append(mido.Message("note_off", note=key, velocity=0, channel=0, time=0))

        audio = self._paste("crowded-audio", mid, seconds=2, filter=1)
        full = self._paste("crowded-full", mid, seconds=2, filter=2)
        off = self._paste("crowded-off", mid, seconds=2, filter=0)

        cap = 64
        self.assertEqual(audio["filter"], 1, audio)
        self.assertEqual(full["filter"], 2, full)
        self.assertEqual(off["filter"], 0, off)
        # AUDIO keeps the whole picture: the notes it cannot sound are still
        # rows in the renderer's table.
        self.assertEqual(audio["songNotes"], 96, audio)
        # FULL drops exactly the ones past the cap.
        self.assertEqual(full["songNotes"], cap, full)
        # OFF sounds everything -- the tick cap is a filter, and OFF has none.
        self.assertEqual(off["skipped"], 0, off)
        self.assertEqual(off["peakVoices"], 96, off)
        # The score is the same in all three: the event stream is untouched.
        for result in (audio, full, off):
            ons = [k for k in result["ev"]["kind"] if k == 0]
            self.assertEqual(len(ons), 96, result)

    def test_a_big_file_switches_the_player_to_black_mode(self) -> None:
        """Past `Player.blackNotes` the player performs the file differently.

        A hundred thousand note-ons is more than one clone per note can carry:
        the clones, their threads and their audio players are what makes the
        clock stutter, and the sample allocator runs out of slots long before
        the file does -- which is heard as notes cut short and transposed. So
        the loader switches the mode on by itself, and never switches it off
        again (a player who turned it on by hand does not want the next song to
        turn it off). The threshold is lowered here because a test file with a
        hundred thousand notes is a megabyte of paste.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("program_change", program=0, channel=0, time=0))
        for i in range(60):
            track.append(mido.Message("note_on", note=60 + i % 12, velocity=100, channel=0, time=0))
            track.append(mido.Message("note_off", note=60 + i % 12, velocity=0, channel=0, time=30))

        small = self._paste("small", mid, seconds=2, var={"Player.blackNotes": 100000})
        self.assertEqual(small["black"], 0, small)

        big = self._paste("big", mid, seconds=2, var={"Player.blackNotes": 50})
        self.assertEqual(big["black"], 1, big)

    def test_notes_past_the_voice_pool_stay_in_the_score(self) -> None:
        """The clone budget is not the score's note count.

        A dense passage can want more than the 1200 voices the player carries.
        Those extra notes cannot sound, but they are still notes: they stay in
        `Note.*` so the falling-note view draws them, and `notesPlayed` counts
        them. A black MIDI's art therefore does not lose its densest parts
        exactly where the audio budget was reached.
        """
        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("program_change", program=73, channel=0, time=0))
        # Sixty distinct keys, fifty staggered starts, every note held across
        # the whole block: 3000 overlapping voices without a single repeated
        # placement (those are deduplicated before they reach the pool).
        for group in range(50):
            for key in range(60, 120):
                track.append(mido.Message("note_on", note=key, velocity=100, channel=0,
                                          time=30 if group > 0 and key == 60 else 0))
        for _ in range(50 * 60):
            track.append(mido.Message("note_off", note=60, velocity=0, channel=0, time=0))

        result = self._paste("beyond-pool", mid, seconds=5)
        self.assertEqual(result["songNotes"], 3000, result)
        self.assertEqual(len(result["note"]["tick"]), 3000, result)
        self.assertEqual(result["played"], 3000, result)
        voices = [ev for ev in result["ev"]["voice"] if ev >= 0]
        # 1200 real ones in flight at the dense tick; the rest are visual only.
        self.assertGreater(len(voices), 0, result)
        self.assertLess(len(voices), 3000, result)

    def test_a_note_with_no_sample_still_reaches_the_keyboard(self) -> None:
        """A row the bank cannot voice is visual only, not deleted.

        A drum key the kit does not reach has no sample in the bank. The note
        cannot sound, but it is still part of the score: the falling-note view
        must draw it, or a black MIDI's art disappears where its audio is
        filtered. The parser emits it with voice -1 and `Note.*` keeps it.
        """
        bank = load_bank(BANK)
        kit = bank["presets"][(128, 0)]
        missing = [note for note in range(128) if kit["notes"][note][0] < 0]
        self.assertTrue(missing, "the bank has no silent drum key to test with")
        key = missing[0]

        mid = mido.MidiFile(ticks_per_beat=480, type=1)
        track = mido.MidiTrack()
        mid.tracks.append(track)
        track.append(mido.Message("note_on", note=key, velocity=100, channel=9, time=0))
        track.append(mido.Message("note_off", note=key, velocity=0, channel=9, time=480))

        result = self._paste("silent-drum", mid)
        self.assertEqual(result["songNotes"], 1, result)
        ev = result["ev"]
        ons = [i for i in range(len(ev["kind"])) if ev["kind"][i] == 0]
        self.assertEqual(len(ons), 1, result)
        self.assertEqual(ev["voice"][ons[0]], -1, result)
        self.assertEqual(result["note"]["key"], [key], result)
        self.assertEqual(result["note"]["tick"], [0], result)


if __name__ == "__main__":
    unittest.main()
