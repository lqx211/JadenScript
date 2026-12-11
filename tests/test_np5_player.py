"""The NotePlayer V5 runtime: the clock and the voice budget.

Two things the script side can get wrong without any audio to hear it:

* the clock. A tick is 1/16 beat, and a song can want more ticks a second than
  the VM has frames. Pacing one tick per frame would play such a song at a
  fraction of its tempo, and the fraction would depend on the frame rate.
* the voice budget. A project may have 300 clones; a clone past the cap is
  silently not created, so a note that asks for one and never gets it also
  never retires, and the count of sounding notes drifts up for good.

Both are measured by running the real build in the real VM (`tools/np5_probe.js`)
rather than by reading the source.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import struct
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

from tests.bank_fixture import fixture_bank

ROOT = Path(__file__).resolve().parent.parent
NP5 = ROOT / "userspace" / "np5"
VM = ROOT / "scratch-vm-develop"
PROBE = ROOT / "tools" / "np5_probe.js"
# The shipped bank is 182 MB; these tests need *a* bank, not that one.
BANK = fixture_bank() / "bank.json"


def sea_slot() -> dict:
    """The seashore's (sprite, slot, semis) in whichever bank is under test.

    A voice is started from a *baked* row: the sprite, the slot inside it and
    the pitch correction are the converter's answer, not the bank's alone. The
    old tests hard-coded the pair the shareware font happened to give program
    122; a different bank (or a re-baked one) moves it, so it is read back here.
    """
    bank = json.loads(BANK.read_text(encoding="utf-8"))
    sprites = sorted(bank["sprites"])
    preset = next(p for p in bank["presets"] if p["bank"] == 0 and p["program"] == 122)
    slot, semis = preset["notes"][67]
    return dict(sprite=sprites.index(preset["sprite"]), slot=int(slot), semis=float(semis))


SEA = sea_slot()

#: `Piano.noteGain` / `Piano.drumGain` in `userspace/np5/main.jsw`: the font's
#: instruments are mastered a little low for this mix, so every melodic note is
#: lifted by one and the kits (which are not) are pulled down by the other.
NOTE_GAIN = 1.1
DRUM_GAIN = 0.7

#: 16 ticks per beat. 198 BPM puts a tick at 19 ms, which is *shorter* than a
#: frame at 30 fps (33 ms) -- the case where pacing one tick per frame would
#: play the song at 57% speed. A slower tempo would not exercise the catch-up.
TEMPO = 198
TICKS_PER_SECOND = TEMPO * 16 / 60

requires_player = unittest.skipUnless(
    BANK.exists() and (VM / "src").is_dir() and shutil.which("node"),
    "needs the generated bank, scratch-vm and node",
)


def note_on(note: int, chan: int = 0) -> dict:
    return {"kind": 0, "chan": chan, "a": note, "b": 100, "voice": 0, "len": 8, "track": 0}


def note_off(note: int, chan: int = 0) -> dict:
    return {"kind": 1, "chan": chan, "a": note, "b": 0, "voice": 0, "len": 0, "track": 0}


def write_song(directory: Path, events: list[dict], tempo: float = TEMPO,
               title: str = "test", lyrics: list[tuple[int, str]] | None = None,
               ticks: int = 512) -> None:
    """A minimal FLDataV2 song, in the shape the converter writes.

    `title` and `lyrics` stand in for what `tools/midi_to_fl2.py` reads out of
    the file: the sequence name, and the `FF 05` events as (tick, words). The
    debug block shows both, so a test that reads the block needs a song that has
    them.
    """
    lyrics = lyrics or []
    keys = ["tick", "kind", "chan", "a", "b", "voice", "len", "track"]
    columns = {key: [event[key] for event in events] for key in keys}
    # Which sample each note plays. Real bakes always write these; a test that
    # leaves them out gets the "" that Scratch compares equal to 0, which is
    # sprite 0 slot 0 -- the first piano sample.
    for key, default in (("sprite", 0), ("slot", 0), ("semis", 0)):
        columns[key] = [event.get(key, default) for event in events]
    names = {
        "Player.EvTick": columns["tick"],
        "Player.EvKind": columns["kind"],
        "Player.EvChan": columns["chan"],
        "Player.EvA": columns["a"],
        "Player.EvB": columns["b"],
        "Player.EvVoice": columns["voice"],
        "Player.EvLen": columns["len"],
        "Player.EvTrk": columns["track"],
        "Player.EvSprite": columns["sprite"],
        "Player.EvSlot": columns["slot"],
        "Player.EvSemis": columns["semis"],
    }
    directory.mkdir(parents=True, exist_ok=True)
    for name, values in names.items():
        (directory / f"{name}.jsa").write_text(json.dumps(values, separators=(",", ":")))
    (directory / "Player.EvIndex.jsa").write_text(json.dumps([columns["tick"][0]] if events else []))
    notes = [{key: event[key] for key in ("tick", "len", "a", "track")} for event in events if event["kind"] == 0]
    for name, key in (("Note.tick", "tick"), ("Note.len", "len"), ("Note.key", "a"), ("Note.trk", "track")):
        (directory / f"{name}.jsa").write_text(json.dumps([note[key] for note in notes]))
    (directory / "Song.LyricTick.jsa").write_text(json.dumps([tick for tick, _ in lyrics]))
    (directory / "Song.LyricText.jsa").write_text(json.dumps([words for _, words in lyrics]))
    (directory / "fl2.json").write_text(json.dumps({"tempo": tempo}))
    # main.jsw includes song/builtin.jsw, the built-in song as hex for the
    # "empty box after a paste" case. A synthetic song has no MIDI behind it, so
    # the fallback is empty -- Load.src starts at 1 and nothing asks for it.
    (directory / "builtin.jsw").write_text('public Song.hex = [""];\n')
    imports = "\n".join(f'import "song/{name}.jsa";' for name in
                        list(names) + ["Player.EvIndex", "Note.tick", "Note.len", "Note.key",
                                       "Note.trk", "Song.LyricTick", "Song.LyricText"])
    (directory / "song.jsw").write_text(
        "// Generated for a test.\n\n"
        f"{imports}\n\n"
        f"public Song.tempo = {int(tempo)};\n"
        f"public Song.pool = 8;\n"
        f"public Song.ticks = {ticks};\n"
        f"public Song.notes = {len(notes)};\n"
        "public Song.hueStep = 10;\n"
        # the three facts the HUD reads and `loader.jsw` restores: the file's
        # name, its size, and how many lyric lines it carried
        f'public Song.title = {json.dumps(title)};\n'
        f'public Song.baked = {json.dumps(title)};\n'
        "public Song.kb = 1;\n"
        f"public Song.lyricCount = {len(lyrics)};\n"
    )


class PlayerTests(unittest.TestCase):
    """Builds a project around a synthetic song, then runs it in the VM."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.dir = Path(cls._tmp.name)

    def _project(self, name: str, events: list[dict], tempo: float = TEMPO,
                 title: str = "test", lyrics: list[tuple[int, str]] | None = None,
                 ticks: int = 512, empty_cjk: bool = False) -> Path:
        """A copy of the player with `events` as its song."""
        work = self.dir / name
        if work.exists():
            return work / "build.sb3"
        work.mkdir(parents=True)
        # Every module main.jsw names, including the body includes: a clone's
        # whole script is voice.inc.jsw, the page lives in terminal.inc.jsw and
        # settings.jsw, and the native sound path in native.jsw. Copying the
        # source directory's modules instead of a list keeps a new one from
        # breaking every test that builds a project.
        for item in sorted(NP5.glob("*.jsw")):
            if item.name != "main.jsw":
                shutil.copy(item, work / item.name)
        shutil.copytree(NP5 / "assets", work / "assets")
        shutil.copytree(fixture_bank(), work / "bank")
        write_song(work / "song", events, tempo, title, lyrics, ticks)
        if empty_cjk:
            (work / "assets" / "lists" / "Cjk.runs.jsa").write_text("[]")
        # doObfuscation would hide the names the probe reads
        source = (NP5 / "main.jsw").read_text().replace("#enable_feature<doObfuscation>;", "")
        (work / "main.jsw").write_text(source)
        out = work / "build.sb3"
        subprocess.run([sys.executable, "-m", "jswc", "build", str(work / "main.jsw"), "-o", str(out)],
                       cwd=ROOT, check=True, capture_output=True)
        return out

    @staticmethod
    def _mix(result: dict, name: str) -> dict[int, list[float]]:
        """voice -> the distinct `name` values it was given, in order."""
        return {voice: values for voice, values in dict(result["mix"][0]).get(name, []) if voice > 0}

    def _run(self, project: Path, seconds: float, fps: int, *args: str) -> dict:
        done = subprocess.run(
            ["node", str(PROBE), str(project), str(seconds), str(fps), "--json", *args],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        return json.loads(done.stdout.strip().splitlines()[-1])

    # -- the menu -----------------------------------------------------------

    def test_the_player_opens_on_its_menu_and_waits(self) -> None:
        """A green flag opens the menu and does *not* start the song.

        The song used to start the moment the flag was clicked, behind a paste
        box. The menu is what replaced that: it names the file that is loaded and
        waits, so the clock must not have advanced by the time it is drawn --
        `Tick.tick` at zero and nothing playing is the whole claim.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("menu", events)

        result = self._run(project, 2, 30, "--home", "--vars", "Tick.tick")
        page = result["settings"][0]
        self.assertEqual(page["home"], 1, f"the menu must be up: {result}")
        self.assertEqual(result["stillPlaying"], 0, f"the clock must not be running: {result}")
        self.assertEqual(result["vars"]["Tick.tick"], 0,
                         f"and no tick may have passed: {result}")
        # It is a painted screen, not a blank one: a menu that failed to draw
        # would pass every check above.
        self.assertGreater(result["strokes"][0], 2000, result)

    def test_start_playing_closes_the_menu_and_starts_the_clock(self) -> None:
        # Long enough to still be playing when the run ends: a song that is over
        # brings the menu back, which is a different claim (see the test below).
        events = [dict(note_on(60 + i % 12), tick=i * 4) for i in range(60)]
        events += [dict(note_off(60 + i % 12), tick=i * 4 + 2) for i in range(60)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("menu-start", events)

        result = self._run(project, 4, 30, "--home", "--vars", "Tick.tick",
                           "--keys", "Enter")
        page = result["settings"][0]
        self.assertEqual(page["home"], 0, f"the menu must be gone: {result}")
        self.assertEqual(result["stillPlaying"], 1, f"and the song playing: {result}")
        self.assertGreater(result["vars"]["Tick.tick"], 4,
                           f"the clock must be ticking: {result}")

    def test_the_menu_opens_settings_and_comes_back_to_it(self) -> None:
        """The page opened from the menu returns to the menu, not to the roll.

        `Home.open` stays 1 behind the settings page, which is what decides where
        "back" goes -- and what the fade has to fade *to* when the page closes.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("menu-settings", events)

        result = self._run(project, 3, 30, "--home", "--keys",
                           "ArrowDown,ArrowDown,Enter")
        page = result["settings"][0]
        self.assertEqual(page["open"], 1, f"the page must be up: {result}")
        self.assertEqual(page["home"], 1, f"with the menu still under it: {result}")

        result = self._run(project, 4, 30, "--home", "--keys",
                           "ArrowDown,ArrowDown,Enter,s")
        page = result["settings"][0]
        self.assertEqual(page["open"], 0, f"the second s must close it: {result}")
        self.assertEqual(page["home"], 1, f"and land back on the menu: {result}")

    def test_the_help_page_turns_and_holds_the_keys(self) -> None:
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("menu-help", events)

        result = self._run(project, 3, 30, "--home", "--keys",
                           "ArrowDown,ArrowDown,ArrowDown,Enter,ArrowRight")
        page = result["settings"][0]
        self.assertEqual(page["homePage"], 1, f"the help must be open: {result}")
        self.assertEqual(page["homeHp"], 2, f"and turned to its second page: {result}")

        # The data the pages are drawn from has to match what they claim to be:
        # four pages, seven rows each, in two lists that are read in step.
        text = (NP5 / "home.jsw").read_text()
        self.assertIn("public Help.at = [1, 8, 15, 22];", text)
        self.assertIn("public Help.rows = 7;", text)

    def test_a_load_that_fails_says_why_and_its_code(self) -> None:
        """A bad paste lands on the load screen with `Load.error`'s code.

        Four bytes that are not `MThd` are error 4 ("not a MIDI file"), which is
        the code the screen prints and the index it uses into `Load.reason`.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("menu-badload", events)
        bad = self.dir / "bad.hex"
        bad.write_text("00010203")

        result = self._run(project, 4, 30, "--home", "--answer", str(bad),
                           "--keys", "ArrowDown,Enter")
        page = result["settings"][0]
        self.assertEqual(page["homePage"], 2, f"the load screen must stay up: {result}")
        self.assertEqual(page["homeLoad"], 2, f"and report a failure: {result}")
        self.assertEqual(page["homeLoadErr"], 4, f"with the parser's code: {result}")

    def test_a_load_of_nothing_just_goes_back_to_the_menu(self) -> None:
        """Cancelling the paste box is not a failure: nothing is announced."""
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("menu-noload", events)

        result = self._run(project, 4, 30, "--home", "--keys", "ArrowDown,Enter")
        page = result["settings"][0]
        self.assertEqual(page["homePage"], 0, f"back on the menu: {result}")
        self.assertEqual(page["homeLoad"], 0, f"with nothing to report: {result}")
        self.assertEqual(result["hud"][0]["title"], "test",
                         f"and the song untouched: {result}")

    def test_a_load_holds_each_step_and_reports_the_work_not_the_wait(self) -> None:
        """The load screen paces itself, and the number it shows is the parse.

        The parse is a warp block -- all four stages can pass inside one frame --
        so the screen holds each step for a quarter of a second, and the result
        waits for the last one. That is why "still loading after a second" is a
        real claim even for a file this small, and why the time on the screen
        (the work, a few milliseconds) is not the time the reader waited.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("menu-paced", events)
        tiny = self.dir / "tiny.hex"
        tiny.write_text("4D546864000000060000000101E0"
                        "4D54726B0000000C"
                        "00903C4008803C4000FF2F00")

        early = self._run(project, 1, 30, "--home", "--answer", str(tiny),
                          "--keys", "ArrowDown,Enter")
        page = early["settings"][0]
        self.assertEqual(page["homeLoad"], 0, f"the result must wait for the steps: {early}")
        self.assertLess(page["homeStage"], 4, f"and the steps must still be coming: {early}")

        done = self._run(project, 4, 30, "--home", "--answer", str(tiny),
                         "--keys", "ArrowDown,Enter")
        page = done["settings"][0]
        self.assertEqual(page["homeLoad"], 1, f"and then the result: {done}")
        self.assertGreaterEqual(page["loadMs"], 1, done)
        self.assertLess(page["loadMs"], 250,
                        f"the reported time is the work, never the animation: {done}")

    def test_q_stops_the_song_and_goes_back_to_the_menu(self) -> None:
        """Q is "stop", not the red button.

        The red button is `stop all`, and it takes the green-flag loop with it --
        so after it there is no player left, no menu, and nothing to press. What
        a reader means by "stop" is the *performance*: the song ends, the notes go
        quiet, and the menu comes back to load or play something else. So Q sets
        `Tick.active` down, which is the same door the end of a song goes through,
        and broadcasts `playerStop` so the voices -- each parked in a wait for the
        length of its own note -- let go now instead of when their notes end.

        Three things say it worked: the clock stops advancing, the menu is asked
        for (`Home.open` is what the loop waits on), and the voices come back to
        zero without the song having reached its last bar.
        """
        events = [dict(note_on(60 + i % 12), tick=i * 4) for i in range(200)]
        events += [dict(note_off(60 + i % 12), tick=i * 4 + 8) for i in range(200)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("quit", events)

        plain = self._run(project, 2, 30)
        stopped = self._run(project, 2, 30, "--keys", "q")
        self.assertGreater(plain["ticks"], 40, f"the song has to be playing: {plain}")
        self.assertLess(stopped["ticks"], plain["ticks"] / 2,
                        f"Q must have stopped the clock: {stopped['ticks']} vs {plain['ticks']}")
        self.assertEqual(stopped["stillPlaying"], 0, f"nothing may still be playing: {stopped}")
        self.assertEqual(stopped["finalVoices"], 0,
                         f"every voice must have let go: {stopped}")

        # ... and Q outranks REPEAT. A stop and the end of a song are the same
        # clock fact, so a repeat that answered the end would answer a stop by
        # playing the song again -- which is a player that cannot be quit from
        # the keyboard once repeat is on.
        stopped = self._run(project, 2, 30, "--keys", "q", "--var", "Set.repeat=1",
                            "--vars", "Tick.active,Tick.quit,Home.open")
        self.assertEqual(stopped["vars"]["Tick.active"], 0,
                         f"REPEAT must not restart a stopped song: {stopped['vars']}")
        self.assertEqual(stopped["vars"]["Tick.quit"], 1, stopped["vars"])
        self.assertEqual(stopped["stillPlaying"], 0, stopped)
        self.assertEqual(stopped["finalVoices"], 0, stopped)

        # ... and the reader is *back at the menu*, not on a frozen stage. This
        # is the half that a `break` got wrong: in this language `break` is
        # `stop this script`, so a `break` in the clock's repeat loop ended the
        # clock thread and with it the green-flag loop that reopens the menu.
        # The music stopped, and nothing else ever happened again.
        #
        # `--home` leaves `Home.open` to the project; the other tests hold it at
        # 0 so they can measure the picture instead of the menu.
        for repeat in (0, 1):
            back = self._run(project, 3, 30, "--json", "--home", "--keys", "Enter,q",
                             "--keygap", "1500", "--var", f"Set.repeat={repeat}",
                             "--vars", "Tick.active,Home.open")
            self.assertEqual(back["vars"]["Tick.active"], 0,
                             f"repeat={repeat}: Q stopped the song: {back['vars']}")
            self.assertEqual(back["vars"]["Home.open"], 1,
                             f"repeat={repeat}: Q put the menu back: {back['vars']}")

    def test_space_pauses_the_clock_and_space_again_resumes_it(self) -> None:
        """Space is the transport's: it holds the song, and it lets it go.

        The clock runs on the wall clock, so "pause" cannot be a `wait` -- the
        time would still pass and the first frame after the resume would be
        seconds behind, which the clock's own resync would answer with a *seek*.
        So a pause is a state (`Tick.paused`) that holds `Tick.nextAt` one tick
        ahead of now on every pass, and everything downstream of it stops: no
        tick fires, the picture sits exactly on the tick it stopped at, and the
        voices -- each parked in a wait for its own note -- are released with the
        same fade `playerStop` gives a stop.

        Four things say it worked: the state, the frozen clock, the position
        pinned to a whole tick, and the voices let go. And a second press has to
        carry on from the same tick, not from the length of the pause.
        """
        events = [dict(note_on(60 + i % 12), tick=i * 4) for i in range(200)]
        events += [dict(note_off(60 + i % 12), tick=i * 4 + 8) for i in range(200)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("pause", events)

        plain = self._run(project, 2.5, 30, "--json", "--var", "Set.hud=2",
                          "--vars", "Tick.tick,Tick.pos,Tick.paused")
        paused = self._run(project, 2.5, 30, "--json", "--var", "Set.hud=2",
                           "--keys", "Space",
                           "--vars", "Tick.tick,Tick.pos,Tick.paused")
        resumed = self._run(project, 2.5, 30, "--json", "--var", "Set.hud=2",
                            "--keys", "Space,Space",
                            "--vars", "Tick.tick,Tick.pos,Tick.paused")

        self.assertGreater(plain["vars"]["Tick.tick"], 40,
                           f"the song has to be playing: {plain['vars']}")
        # The state, and the fact that a pause is *not* a stop: the performance
        # is still on, so the clock's loop has not left and the menu is not back.
        self.assertEqual(paused["vars"]["Tick.paused"], 1, paused["vars"])
        self.assertEqual(paused["stillPlaying"], 1, "a pause is not the end of the song")
        self.assertLess(paused["vars"]["Tick.tick"], plain["vars"]["Tick.tick"] / 3,
                        f"the clock must have stopped early: {paused['vars']} vs {plain['vars']}")
        # The picture is frozen *on* the tick, not creeping to the next one.
        self.assertEqual(paused["vars"]["Tick.pos"], paused["vars"]["Tick.tick"],
                         f"a paused picture does not advance: {paused['vars']}")
        self.assertEqual(paused["finalVoices"], 0,
                         f"the sounding notes let go: {paused}")
        # The cue: the line that stopped says so.
        self.assertTrue(paused["hud"][0]["lines"][0].startswith("|| "),
                        paused["hud"][0]["lines"][0])
        self.assertFalse(plain["hud"][0]["lines"][0].startswith("|| "),
                         plain["hud"][0]["lines"][0])

        # ... and the second press carries on: past the pause, short of where an
        # unpaused run would have got to, because the paused time is not owed.
        self.assertEqual(resumed["vars"]["Tick.paused"], 0, resumed["vars"])
        self.assertGreater(resumed["vars"]["Tick.tick"], paused["vars"]["Tick.tick"] * 2,
                           f"the clock has to move again: {resumed['vars']}")
        self.assertLess(resumed["vars"]["Tick.tick"], plain["vars"]["Tick.tick"],
                        f"the paused time is not played back: {resumed['vars']} vs {plain['vars']}")

    def test_k_and_j_seek_a_bar_and_shift_seeks_eight(self) -> None:
        """A jump moves the clock, the cursors and the mixer -- not the voices.

        Setting the tick alone is not a seek: it would leave the dispatcher at
        the old position, the mixer on the old controllers, the tempo on the
        old value and the renderer drawing from the old note. So `seekJump`
        stops what is sounding, moves both cursors by binary search, and replays
        every *state* row in between through the same `dispatch` the clock uses.
        Notes are counted but never replayed -- a jump past a passage must not
        fire it.

        One bar either way, eight with shift. The destination is snapped to the
        bar grid, so three presses land on three bars rather than on three
        ticks-with-a-bar-added.
        """
        events = [dict(note_on(60 + i % 12), tick=i * 32) for i in range(200)]
        events += [dict(note_off(60 + i % 12), tick=i * 32 + 8) for i in range(200)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("seek", events, ticks=8000)

        def run(*keys: str) -> dict:
            args = ["--json", "--var", "Set.hud=2"]
            if keys:
                args += ["--keys", ",".join(keys)]
            out = self._run(project, 2, 30, *args,
                            "--vars", "Tick.tick,Tick.seekTo,Player.cursor,Note.cursor")
            return out["vars"]

        plain = run()
        one = run("k")
        eight = run("Shift+k")
        three = run("k", "k", "k")

        bar = 64                                # 4 beats of sixteen ticks
        self.assertEqual(one["Tick.seekTo"], bar,
                         f"one bar on from bar zero: {one}")
        self.assertEqual(eight["Tick.seekTo"], 8 * bar,
                         f"eight bars on: {eight}")
        self.assertEqual(three["Tick.seekTo"], 3 * bar,
                         f"three presses, three bars: {three}")
        # ... and the song carries on from there, so the run ends up ahead of a
        # plain play by roughly the distance jumped.
        self.assertGreater(one["Tick.tick"], plain["Tick.tick"], one)
        self.assertGreater(eight["Tick.tick"], one["Tick.tick"], eight)
        # Both cursors moved with the clock: the event cursor is somewhere new,
        # and the renderer's cursor points at a note that has not started.
        self.assertGreater(one["Player.cursor"], 1, one)
        self.assertGreater(one["Note.cursor"], 1, one)

    def test_p_is_a_panic_that_does_not_move_the_clock(self) -> None:
        """`P` is all-notes-off for the note that will not stop.

        Not a stop and not a pause: the performance keeps going from exactly
        where it is. What changes is that every voice is cut where it stands --
        straight to zero, no fade, because the reader is saying "now" -- and the
        channel columns come back to zero, which is what a stuck voice would
        otherwise keep counting for ever.
        """
        # Ten long notes, all struck before the key is pressed and none struck
        # after: what is left at the end of the run is what the panic did, not
        # what started again behind it.
        events = [dict(note_on(60 + i), tick=i, len=900) for i in range(10)]
        events += [dict(note_off(60 + i), tick=900) for i in range(10)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("panic", events)

        plain = self._run(project, 2, 30, "--json", "--vars", "Tick.tick")
        cut = self._run(project, 2, 30, "--json", "--keys", "p",
                        "--vars", "Tick.tick,Mix.active[1]")

        self.assertGreater(plain["vars"]["Tick.tick"], 40, plain["vars"])
        # The clock is untouched: a panic is not a stop.
        self.assertGreater(cut["vars"]["Tick.tick"], plain["vars"]["Tick.tick"] / 2,
                           f"the song keeps playing through a panic: {cut['vars']}")
        self.assertEqual(cut["stillPlaying"], 1, cut)
        self.assertEqual(cut["finalVoices"], 0, f"every voice was cut: {cut}")
        self.assertEqual(cut["vars"]["Mix.active[1]"], 0,
                         f"the channel column is back to zero: {cut['vars']}")

    def test_speed_scales_the_clock_and_not_the_score(self) -> None:
        """SPEED is a practice control: the same score, at another tempo.

        It scales the clock's tick length and nothing else -- no sample is
        repitched, no note is lengthened, the score's own seconds are unchanged,
        and the song still ends on the same bar. So what is asserted is the tick
        *rate*: half speed covers half the ground in the same wall time, and the
        tempo the transport reports is the one being heard.
        """
        events = [dict(note_on(60 + i % 12), tick=i * 4) for i in range(200)]
        events += [dict(note_off(60 + i % 12), tick=i * 4 + 8) for i in range(200)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("speed", events)

        def run(speed: int) -> dict:
            return self._run(project, 3, 30, "--json", "--var", f"Set.speed={speed}",
                             "--vars", "Tick.seconds,Player.midiSpeed")

        full = run(100)
        half = run(50)
        fast = run(150)

        # The tick is a wall-clock length, so the *rate* is the inverse of it.
        self.assertAlmostEqual(half["vars"]["Tick.seconds"], full["vars"]["Tick.seconds"] * 2,
                               places=6, msg=half["vars"])
        self.assertAlmostEqual(fast["vars"]["Tick.seconds"], full["vars"]["Tick.seconds"] / 1.5,
                               places=6, msg=fast["vars"])
        # ... and the run really does cover less ground at half speed. 3 s is 190
        # ticks at full speed and 80 at half, which no frame-rate wobble can hide.
        self.assertGreater(full["ticks"], half["ticks"] * 1.8,
                           f"half speed covers half the score: {full['ticks']} vs {half['ticks']}")
        self.assertGreater(fast["ticks"], full["ticks"], fast["ticks"])
        # The file's tempo is untouched: SPEED is a reader's setting, not an edit.
        self.assertEqual(half["vars"]["Player.midiSpeed"], full["vars"]["Player.midiSpeed"])

    def test_repeat_plays_the_song_again_from_the_top_with_a_fresh_mixer(self) -> None:
        """REPEAT sends the song back to zero, through `prepare`, not just the clock.

        The trap is that the *mixer* is not part of the clock. A song that ends
        with the channel faded out (or a pedal down, or a tempo half way through
        a ritardando) leaves those values in `Mix.*`, and a repeat that only
        rewound the tick would play the second pass into a mixer the first pass
        left behind -- silent, or flat, or at the wrong tempo. `prepare` is the
        one place that rebuilds all of it, so a repeat calls it.

        The file here sets the channel volume to 127 at tick 0 and to 0 at tick
        56 of an eight-bar song, so "the mixer was rebuilt" and "the pass is
        young" are the same assertion: a run of four seconds is somewhere near
        the start of a later pass, where the volume must be 127 again.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=4)]
        events.append({"kind": 4, "chan": 0, "a": 127, "b": 0, "voice": -1, "len": 0, "track": 0,
                       "tick": 0})
        events.append({"kind": 4, "chan": 0, "a": 0, "b": 0, "voice": -1, "len": 0, "track": 0,
                       "tick": 56})
        events += [dict(note_on(64), tick=60), dict(note_off(64), tick=62)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("repeat", events, ticks=62)

        once = self._run(project, 4, 30, "--json",
                         "--vars", "Tick.tick,Tick.active,Player.notesPlayed,Mix.vol[1]")
        again = self._run(project, 4, 30, "--json", "--var", "Set.repeat=1",
                          "--vars", "Tick.tick,Tick.active,Player.notesPlayed,Mix.vol[1]")

        # Without repeat the song is over: parked on its last bar, clock down.
        self.assertEqual(once["vars"]["Tick.active"], 0, f"the song has ended: {once['vars']}")
        self.assertEqual(once["vars"]["Mix.vol[1]"], 0,
                         f"and left the channel faded out: {once['vars']}")
        # With repeat it is playing again, and the volume it is playing into is
        # the tick-0 value from a fresh `prepare`, not the zero the last pass
        # ended on.
        self.assertEqual(again["vars"]["Tick.active"], 1, f"still playing: {again['vars']}")
        self.assertLess(again["vars"]["Tick.tick"], once["vars"]["Tick.tick"],
                        f"back near the top of a later pass: {again['vars']}")
        self.assertEqual(again["vars"]["Mix.vol[1]"], 127,
                         f"the mixer was rebuilt, not inherited: {again['vars']}")
        # The song's own progress counter restarted with it.
        self.assertLess(again["vars"]["Player.notesPlayed"], 3,
                        f"the note count is this pass's: {again['vars']}")

        # With REPEAT off the same ending goes *back to the menu* instead --
        # through the same flag, so this is also the check that ending a song
        # does not end the clock thread (`break` in this language is `stop this
        # script`, and a clock that stops here never shows the menu again).
        back = self._run(project, 4, 30, "--json", "--home", "--keys", "Enter",
                         "--vars", "Tick.active,Home.open,Tick.quit")
        self.assertEqual(back["vars"]["Tick.active"], 0, f"the song ended: {back['vars']}")
        self.assertEqual(back["vars"]["Home.open"], 1,
                         f"and the menu came back: {back['vars']}")

    def test_the_transport_rows_toggle_and_step(self) -> None:
        """REPEAT and SPEED are ordinary rows: same arrows, same space, same pencil.

        `,` from the top wraps to TRANSPORT, so the two rows are one keystroke
        from anywhere: space flips REPEAT, and the row below steps SPEED by 5%
        a press. A row that could only be set by editing `main.jsw` is not a
        setting.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("transport", events)

        result = self._run(project, 3, 30, "--keys",
                           "s,Comma,Space,ArrowDown,ArrowRight,ArrowRight")
        page = result["settings"][0]
        self.assertEqual(page["cursor"], 17, result)       # the SPEED row
        self.assertEqual(page["repeat"], 1, f"space flipped REPEAT: {page}")
        self.assertEqual(page["speed"], 110, f"two rights are +10%: {page}")

        # The pencil takes a number, and the row's own limits are the ones that
        # apply: typing 999 lands on 150, not on a song the clock cannot pace.
        result = self._run(project, 3, 30, "--keys",
                           "s,Comma,ArrowDown,Enter,9,9,9,Enter")
        self.assertEqual(result["settings"][0]["speed"], 150, result)

    def test_daw_mode_three_gates_and_a_warning(self) -> None:
        """DAW mode is a request, and the request has three gates and a warning.

        A black MIDI is refused (there is no window that shows a hundred thousand
        notes), a song over 40,000 notes is refused for the same reason, and a
        stage under 640 x 480 is refused because the page is laid out in stage
        pixels and the tracks would not fit. Only then does the warning appear --
        and only *its* Yes opens the mode: a refusal's OK closes the dialog, it
        does not enter the thing it just refused.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("dawgate", events, ticks=200)

        def run(*args: str, stage: str = "960x720") -> dict:
            return self._run(project, 3, 30, "--json", "--stage", stage, *args,
                             "--vars", "Daw.on,Daw.open,Daw.reason,Daw.sel,Set.view")["vars"]

        # V is the cycle: 3D -> 2D -> the question. The default answer is No.
        self.assertEqual(run("--keys", "v")["Set.view"], 1)
        warning = run("--keys", "v,v")
        self.assertEqual((warning["Daw.open"], warning["Daw.reason"]), (1, 0), warning)
        self.assertEqual(warning["Daw.sel"], 0, f"No is the default: {warning}")
        self.assertEqual(warning["Daw.on"], 0, f"asking is not entering: {warning}")

        # Yes enters; No (the return key on the default) does not.
        yes = run("--keys", "v,v,Right,Enter")
        self.assertEqual((yes["Daw.on"], yes["Set.view"]), (1, 2), yes)
        no = run("--keys", "v,v,Enter")
        self.assertEqual((no["Daw.on"], no["Daw.open"], no["Set.view"]), (0, 0, 1), no)

        # The three refusals, each with its own reason.
        for reason, extra in ((1, ("--var", "Player.black=1")),
                              (2, ("--var", "Song.notes=45000")),
                              (3, ())):
            stage = "480x360" if reason == 3 else "960x720"
            got = run("--keys", "v,v", *extra, stage=stage)
            self.assertEqual((got["Daw.open"], got["Daw.reason"]), (2, reason),
                             f"refusal {reason}: {got}")
            self.assertEqual(got["Daw.on"], 0, got)

        # 30,000 notes is inside the limit: it gets the warning, not a refusal.
        big = run("--keys", "v,v", "--var", "Song.notes=30000")
        self.assertEqual((big["Daw.open"], big["Daw.reason"]), (1, 0), big)

        # A refusal's OK closes it and nothing more.
        closed = run("--keys", "v,v,Enter", "--var", "Player.black=1")
        self.assertEqual((closed["Daw.open"], closed["Daw.on"]), (0, 0), closed)

        # ... and V in the DAW is the way out, back to the roll.
        left = run("--var", "Daw.on=1", "--var", "Set.view=2", "--keys", "v")
        self.assertEqual((left["Daw.on"], left["Set.view"]), (0, 0), left)

    def test_the_daw_draws_no_keyboard(self) -> None:
        """The DAW is a different application, not a third roll.

        What "the entire piano UI is gone" means, exactly: the keyboard is
        painted by the frame loop and by nothing else, so a counter on it is the
        claim rather than a guess at one. In the roll it moves every frame; in
        the DAW it must not move at all -- while the song keeps playing, which
        is what `ticks` says.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("dawscene", events, ticks=200)

        def run(*args: str) -> dict:
            return self._run(project, 2, 30, "--json", "--stage", "960x720", *args,
                             "--vars", "Piano.keysPaints,Tick.tick")["vars"]

        roll = run()
        daw = run("--var", "Daw.on=1", "--var", "Set.view=2")
        self.assertGreater(roll["Piano.keysPaints"], 20,
                           f"the roll paints its keyboard every frame: {roll}")
        self.assertEqual(daw["Piano.keysPaints"], 0,
                         f"and the DAW paints none of it: {daw}")
        self.assertGreater(daw["Tick.tick"], 20,
                           f"... while the song keeps playing: {daw}")

    def test_the_arrange_window_stays_when_the_song_ends(self) -> None:
        """The end of a song is not the end of the screen.

        The menu used to reopen the moment the clock stopped, which threw the
        arrange window away while the reader was still reading it -- and it is
        the one screen in the player that is a still picture of the whole song,
        read long after the last note. It stays up now, and Space (the key the
        keys card already calls "hold or release") asks for another pass, which
        is a `prepare` -- `Tick.gen` is the count of starts, so a second one is
        proof the song really began again rather than the clock being nudged.
        """
        events = [dict(note_on(60), tick=0, len=8), dict(note_off(60), tick=8)]
        # A very fast song: the clock runs to the end bar (one bar, 64 ticks)
        # inside the probe's first quarter second, so the Space below lands
        # *after* the song and not on a pause.
        project = self._project("dawstay", events, ticks=64, tempo=2400)

        def run(*args: str) -> dict:
            return self._run(project, 3, 30, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Daw.on,Home.open,Set.view,Tick.active,"
                                       "Tick.tick,Tick.gen")["vars"]

        ended = run()
        self.assertEqual((ended["Daw.on"], ended["Set.view"]), (1, 2),
                         f"still in the arrange window: {ended}")
        self.assertEqual(ended["Home.open"], 0,
                         f"and the menu has not come back over it: {ended}")
        self.assertEqual(ended["Tick.active"], 0, f"with the song over: {ended}")
        self.assertGreaterEqual(ended["Tick.tick"], 64, ended)

        again = run("--repeat", "--keys", "Space", "--keyat", "1500")
        self.assertGreaterEqual(again["Tick.gen"], 2,
                                f"Space started the song again: {again}")
        self.assertEqual((again["Daw.on"], again["Home.open"]), (1, 0), again)

    def test_a_chinese_title_is_drawn_from_the_second_face(self) -> None:
        """A MIDI title can be Chinese, and the pen face is a Latin one.

        The corpus this player was written for names files in Chinese, and a
        title is *data*: the player cannot read a letter's case or its script,
        so the only thing it can do is fall back to a face that carries the
        character. `Cjk.end` is the proof that it happened -- the packed glyph
        was unpacked into the run list the drawing loop already uses -- and the
        `#` on the title is the other half: a data string keeps the word-initial
        capitals the literals no longer use.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("cjk", events, ticks=64, title="超好听-鸟の诗")

        got = self._run(project, 3, 30, "--json", "--home", "--stage", "960x720",
                        "--vars", "Cjk.end,Cjk.n,Ui.n,Song.title,Cjk.of,Cjk.len")["vars"]
        self.assertIn("超好听", got["Song.title"], got)
        self.assertGreater(got["Cjk.n"], 3000, f"the second face is not there: {got}")
        self.assertGreater(got["Cjk.end"], 10,
                           f"no Chinese glyph was ever unpacked: {got}")
        # Both faces share one cell space: `Cjk.n` cells of the fallback face and
        # `Ui.n` of the interface one, and the map is padded for both once.
        self.assertEqual(len(got["Cjk.of"]), got["Cjk.n"] + got["Ui.n"],
                         "the cell map is padded for both faces once")
        # A cell points at an *item* of the run list, and a run is three items:
        # the second glyph starts three items a run into the first one's. Off by
        # a third and it reads x, y and length from the middle of the previous
        # glyph's runs -- which draws, so nothing looks broken in the counters,
        # and every character after the first comes out as bars.
        cells = sorted((of, count) for of, count in zip(got["Cjk.of"], got["Cjk.len"])
                       if of > 0)
        runs = 0
        for of, count in cells:
            self.assertEqual(of, runs * 3 + 1,
                             f"a cell does not point at the start of its runs: {cells}")
            runs += count

    def test_the_daw_warning_dims_the_screen_and_flies_in(self) -> None:
        """The warning is an entrance, not an interruption.

        Two things have to be true for it to be one animation: it has to *run*
        (`Daw.steps` counts the frames of the entrance) and it has to *settle*
        (`Daw.anim` ends at 1) -- an entrance that never settles would leave a
        dialog that takes no answer, and one that never runs is the jolt the
        animation exists to remove. `Daw.dims` is the backdrop: the screen goes
        dark under the panel, so the two cannot be one without the other.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("dawanim", events, ticks=200)

        def run(*args: str) -> dict:
            return self._run(project, 4, 30, "--json", "--stage", "960x720", *args,
                             "--vars", "Daw.on,Daw.open,Daw.anim,Daw.steps,Daw.dims,Daw.bye")["vars"]

        asked = run("--keys", "v,v")
        self.assertEqual(asked["Daw.open"], 1, asked)
        self.assertGreater(asked["Daw.steps"], 2, f"the entrance did not run: {asked}")
        self.assertGreater(asked["Daw.dims"], 0, f"the screen was never dimmed: {asked}")
        self.assertEqual(asked["Daw.anim"], 1, f"the entrance did not settle: {asked}")
        self.assertEqual(asked["Daw.bye"], 0, asked)

        # ... and it is still answerable once it has landed: the exit animation
        # is a delay, not a lock.
        yes = run("--keys", "v,v,Right,Enter")
        self.assertEqual((yes["Daw.on"], yes["Daw.open"], yes["Daw.bye"]), (1, 0, 0), yes)

    def test_the_daw_warning_is_drawn_over_the_settings_page(self) -> None:
        """A question asked from the page has to be *visible* over it.

        The dialog is drawn by the loop that owns the pen layer, and a page owns
        the layer while it is up -- so drawing it only at the end of the picture
        branch put a modal on screen that nothing painted, while `dawPoll` took
        every click: the pointer went nowhere, on a screen that looked stuck.
        `Daw.paints` is the claim a test can make about it (a modal that was
        never drawn leaves no other trace), and the button underneath is the
        second half: what was invisible has to be clickable once it is there.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("dawmodal", events, ticks=200)

        def run(*args: str) -> dict:
            # The page is a slow screen to drive: a 120 ms tap can fall inside
            # one of its repaints, so the keys are held and spaced.
            # Six seconds: the third key is posted at 2.2 s, so a click on the
            # dialog needs a run that is still going when it arrives.
            return self._run(project, 6, 30, "--json", "--stage", "960x720",
                             "--keyhold", "400", "--keygap", "900", *args,
                             "--vars", "Set.open,Daw.open,Daw.on,Set.view,Daw.paints")["vars"]

        # S opens the page; V twice is the cycle 3D -> 2D -> the question.
        asked = run("--keys", "s,v,v")
        self.assertEqual((asked["Set.open"], asked["Daw.open"]), (1, 1), asked)
        self.assertGreater(asked["Daw.paints"], 0,
                           f"the dialog over the page was never drawn: {asked}")
        self.assertEqual(asked["Daw.on"], 0, f"asking is not entering: {asked}")

        # ... and its Yes answers from there: the page closes, the DAW opens.
        yes = run("--keys", "s,v,v", "--click", "626,426", "--click-at", "4200")
        self.assertEqual((yes["Set.open"], yes["Daw.open"], yes["Daw.on"], yes["Set.view"]),
                         (0, 0, 1, 2), yes)

        # No leaves the page exactly as it was, with the roll still flat.
        no = run("--keys", "s,v,v", "--click", "522,426", "--click-at", "4200")
        self.assertEqual((no["Set.open"], no["Daw.open"], no["Daw.on"], no["Set.view"]),
                         (1, 0, 0, 1), no)

    def test_the_daw_lists_the_channels_that_have_notes(self) -> None:
        """A track is a channel, and a channel with no notes has no track.

        The list is a list of what the file contains: an empty row is a promise
        that something is there, and a song that writes three channels has three
        parts, not sixteen slots. The counts on the rows have to add up to the
        song as well -- a row is a claim about how much music is in it, and a
        wrong number is worse than no row.
        """
        events = [
            dict(note_on(60, chan=0), tick=0, len=8),
            dict(note_off(60, chan=0), tick=8),
            dict(note_on(64, chan=2), tick=4, len=4),
            dict(note_off(64, chan=2), tick=8),
            dict(note_on(67, chan=2), tick=12, len=4),
            dict(note_off(67, chan=2), tick=16),
            dict(note_on(72, chan=9), tick=16, len=8),
            dict(note_off(72, chan=9), tick=24),
        ]
        project = self._project("dawtracks", events, ticks=64)
        got = self._run(project, 2, 20, "--json", "--stage", "960x720",
                        "--var", "Daw.on=1", "--var", "Set.view=2",
                        "--vars", "Daw.rows,Daw.rowCh,Daw.rowN,Song.notes")["vars"]
        self.assertEqual(got["Daw.rows"], 3, f"three channels, three tracks: {got}")
        self.assertEqual(got["Daw.rowCh"], [1, 3, 10],
                         f"channel 1, then 3, then the drum channel: {got}")
        self.assertEqual(sum(got["Daw.rowN"]), 4, f"the rows count every note: {got}")

    def test_the_daw_zooms_the_arrangement_and_lists_only_its_window(self) -> None:
        """The arrange pane is a window on the song, and the zoom moves it.

        Two claims, and they are the same claim from both ends: `zx` divides the
        song into that many screens, and the notes drawn are the ones *inside*
        the screen -- so zooming in is a lens on the music rather than a stretch
        of a fixed sketch. The slider is the pointer's way to do it, and a click
        on its track has to land on a zoom the drawing agrees with.
        """
        events = []
        for i in range(120):
            events += [dict(note_on(60 + i % 12, chan=0), tick=i * 8, len=6),
                       dict(note_off(60 + i % 12, chan=0), tick=i * 8 + 6)]
        project = self._project("dawzoom", events, ticks=1024)

        def run(*args: str) -> dict:
            return self._run(project, 2, 24, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Daw.zx,Daw.viewSpan,Daw.viewAt,Daw.mkN,Daw.mT,Daw.mL,Daw.zy")["vars"]

        wide = run()
        self.assertEqual(wide["Daw.zx"], 1, f"the pane opens on the whole song: {wide}")
        self.assertAlmostEqual(wide["Daw.viewSpan"], 1024, delta=2, msg=wide)

        lens = run("--var", "Daw.zx=4")
        self.assertAlmostEqual(lens["Daw.viewSpan"], 256, delta=2, msg=lens)
        self.assertGreater(lens["Daw.mkN"], 0, f"and it still draws notes: {lens}")
        # A note is a *bar*: the mark table carries its length, and a length is
        # what the bar is drawn from. Without this the picture is dots again.
        self.assertEqual(len(lens["Daw.mL"]), lens["Daw.mkN"], lens)
        self.assertGreater(max(lens["Daw.mL"]), 1,
                           f"every mark is one tick long, so no bar has a length: {lens}")
        for tick in lens["Daw.mT"]:
            self.assertLessEqual(tick, lens["Daw.viewAt"] + 260,
                                 f"a note outside the window was drawn: {tick} in {lens}")

        # The slider: its track is 50 px wide at the right end of the bar, so a
        # click three quarters along it is zoom six of eight.
        slid = run("--click", "940,17", "--click-at", "1500")
        self.assertGreater(slid["Daw.zx"], 5, f"the slider sets the zoom: {slid}")

    def test_the_playhead_keeps_its_own_time(self) -> None:
        """The cursor moves more often than the picture under it is rebuilt.

        A pen layer is one canvas for the whole stage and has no partial erase,
        so a cursor drawn *inside* the arrangement can only move when the
        arrangement is repainted -- which, at forty thousand strokes a screen, is
        a handful of times a second, and reads as a stutter. The line is a
        costume moved by a sprite of its own instead, so the two rates separate:
        that is the claim, and `Play.drawn` against `Piano.paints` is the number
        that says it.

        The other half is the gate: a page over the DAW, or an event list that
        has taken the pane's room, leaves nothing for the cursor to point at, and
        a line drawn across a menu is a bug, not a decoration.
        """
        events = [dict(note_on(60), tick=0, len=8), dict(note_off(60), tick=8)]
        project = self._project("dawcursor", events, ticks=200)

        def run(stage: str, *args: str) -> dict:
            return self._run(project, 3, 20, "--json", "--stage", stage,
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Play.n,Play.drawn,Piano.paints,Daw.pane")["vars"]

        daw = run("960x720")
        self.assertGreater(daw["Play.drawn"], 0, f"the cursor draws in the DAW: {daw}")
        self.assertGreater(daw["Play.n"], daw["Piano.paints"] * 10,
                           f"on a loop of its own, not the picture's: {daw}")

        # The list is a column of the window now, not a panel dropped over it, so
        # both stages show both -- the arrangement is what gives way, and the
        # cursor keeps a picture to point at.
        for stage in ("480x360", "960x720"):
            listed = run(stage, "--var", "Daw.events=1")
            self.assertEqual(listed["Daw.pane"], 1,
                             f"{stage} shows the list beside the picture: {listed}")
            self.assertGreater(listed["Play.drawn"], 0,
                               f"and the cursor keeps running: {listed}")

    def test_opening_the_event_list_narrows_the_window_and_does_not_zoom(self) -> None:
        """The list takes width from the arrangement; it does not shrink the bars.

        Squeezing the same span into a narrower lane is a zoom-out nothing asked
        for: every bar gets shorter and the note under the pointer slides out from
        under it on the frame the panel opens. The window narrows instead, so a
        bar is always the same number of pixels -- `viewSpan / laneWidth` is the
        number that proves it, and it is the same with the list shut and open.
        """
        events = [dict(note_on(60), tick=0, len=8), dict(note_off(60), tick=8)]
        project = self._project("dawscale", events, ticks=4000)

        def run(*args: str) -> dict:
            return self._run(project, 3, 20, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Daw.viewSpan,Daw.laneR,Daw.side,Daw.evOn")["vars"]

        shut = run()
        open_ = run("--var", "Daw.events=1")
        self.assertGreater(open_["Daw.evOn"], 0, f"the list is a column: {open_}")
        self.assertLess(open_["Daw.viewSpan"], shut["Daw.viewSpan"],
                        f"and it takes width from the window: {open_} / {shut}")
        ticks_per_pixel = shut["Daw.viewSpan"] / (shut["Daw.laneR"] - shut["Daw.side"] - 8)
        opened = open_["Daw.viewSpan"] / (open_["Daw.laneR"] - open_["Daw.side"] - 8)
        self.assertAlmostEqual(opened, ticks_per_pixel, delta=ticks_per_pixel * 0.02,
                               msg=f"the bars keep their scale: {open_} / {shut}")

    def test_the_lcd_pads_the_bar_field_to_the_song(self) -> None:
        """A hundred and fourteen bars means three digits, and the padding is dim.

        The bar field is as wide as the song's last bar -- 001, 002, ... 114 -- and
        the zeros that pad it are drawn in the panel's grey because they are not
        part of the number. `Daw.pad` is that width; the dimming is the same number
        applied to the leading zeros only, which is why the *tick* field's zeros
        stay bright: a tick really is 060.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]

        def pad(ticks: int) -> int:
            project = self._project(f"lcd{ticks}", events, ticks=ticks)
            return self._run(project, 3, 20, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2",
                             "--vars", "Daw.pad")["vars"]["Daw.pad"]

        self.assertEqual(pad(6 * 64), 1, "six bars is one digit")
        self.assertEqual(pad(42 * 64), 2, "forty-two bars is two")
        self.assertEqual(pad(114 * 64), 3, "a hundred and fourteen is three")

    def test_q_in_the_daw_asks_before_it_quits(self) -> None:
        """A quit is the one irreversible thing here, so it asks.

        The question opens on **No** -- Enter is the reflex, and a player that
        stops because someone pressed Enter lost the song they loaded -- and the
        arrows move between the two answers. Yes is the same ending the roll's `Q`
        has: the clock stops and the menu comes back.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("dawquit", events, ticks=400)

        def run(*args: str) -> dict:
            return self._run(project, 3, 30, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2",
                             "--keygap", "500", *args,
                             "--vars", "Daw.open,Daw.sel,Daw.ask,Daw.reason,"
                                       "Tick.quit,Tick.active,Daw.on")["vars"]

        asked = run("--keys", "q")
        self.assertEqual(asked["Daw.open"], 1, f"Q asks: {asked}")
        self.assertEqual(asked["Daw.ask"], 1, f"and it is the quit question: {asked}")
        self.assertEqual(asked["Daw.reason"], 4, asked)
        self.assertEqual(asked["Daw.sel"], 0, f"on No: {asked}")
        self.assertEqual(asked["Tick.quit"], 0, f"and nothing has stopped: {asked}")

        # Enter without choosing is No: the song keeps playing.
        kept = run("--keys", "q,Enter")
        self.assertEqual(kept["Daw.open"], 0, f"Enter takes the default: {kept}")
        self.assertEqual(kept["Tick.quit"], 0, f"which is no: {kept}")
        self.assertEqual(kept["Daw.on"], 1, f"and the DAW is still up: {kept}")

        # Left picks Yes, and Enter on it stops the performance.
        quit_ = run("--keys", "q,ArrowLeft,Enter")
        self.assertEqual(quit_["Tick.quit"], 1, f"Yes quits: {quit_}")
        self.assertEqual(quit_["Tick.active"], 0, f"the clock stops: {quit_}")
        self.assertEqual(quit_["Daw.on"], 0, f"and the DAW lets go of the screen: {quit_}")

    def test_the_toolbar_offers_the_three_views(self) -> None:
        """The row under the transport: back, three menus, two switches.

        `View` is the menu that matters -- it is the same three views the chips
        offer, and choosing one from it leaves the DAW exactly as a chip does.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("dawtool", events, ticks=400)

        def run(*args: str) -> dict:
            return self._run(project, 3, 40, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2",
                             *args,
                             "--vars", "Daw.menu,Daw.hov,Set.view,Daw.on,"
                                       "Daw.follow,Daw.pad")["vars"]

        # The buttons are measured, so the y is the only fixed part: the toolbar
        # is 44..66 and `View` is the third of the three.
        base = run("--click", "117,55", "--click-at", "2000")
        self.assertEqual(base["Daw.menu"], 3, f"View opens its menu: {base}")
        chosen = run("--click", "117,55", "--click2", "140,96",
                     "--click-at", "1500", "--click2-at", "2400")
        self.assertEqual(chosen["Set.view"], 1, f"2D Roll is one of them: {chosen}")
        self.assertEqual(chosen["Daw.on"], 0, f"and it leaves the DAW: {chosen}")

    def test_scroll_in_play_keeps_the_playhead_in_the_middle(self) -> None:
        """`>|<`: the window is a camera on the playhead, and it can be let go.

        Off, the window is a page: it stays where the reader put it until the
        playhead reaches its right-hand end, then starts the next one. On, the
        window eases after the playhead, which therefore sits in the middle of
        the lane and the tracks move under it -- and at the top of the song the
        easing has nothing to do yet, so the playhead crosses from the left edge
        to the middle on its own first.

        The sample is taken while the playhead is between the middle and the
        page's right-hand end, which is the stretch where the two disagree: the
        page has not moved at all and the camera has.
        """
        events = [dict(note_on(60), tick=0, len=1500), dict(note_off(60), tick=1500)]
        project = self._project("dawfollow", events, ticks=1000)

        def run(*args: str) -> dict:
            return self._run(project, 1.5, 30, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2",
                             "--var", "Daw.zx=8", *args,
                             "--vars", "Tick.tick,Daw.viewAt,Daw.viewSpan,"
                                       "Daw.follow,Daw.tx[1..5]")["vars"]

        centred = run()
        span = centred["Daw.viewSpan"]
        self.assertGreater(centred["Tick.tick"], span * 0.6,
                           f"the sample must be past the middle: {centred}")
        self.assertGreater(centred["Daw.viewAt"], span * 0.05,
                           f"scroll in play moves the window: {centred}")
        self.assertAlmostEqual((centred["Tick.tick"] - centred["Daw.viewAt"]) / span,
                               0.5, delta=0.15,
                               msg=f"and keeps the playhead central: {centred}")

        paged = run("--var", "Daw.follow=0")
        self.assertGreater(paged["Tick.tick"], paged["Daw.viewSpan"] * 0.6,
                           f"the same sample: {paged}")
        self.assertLess(paged["Tick.tick"], paged["Daw.viewSpan"] * 0.85,
                        f"before the page turns: {paged}")
        self.assertEqual(paged["Daw.viewAt"], 0,
                         f"a page that has not turned is where it was: {paged}")

        # The button is the switch, and the drag is the hand: a reader who moves
        # the picture has said where the window belongs, so the camera lets go.
        sw = round(centred["Daw.tx[1..5]"][4] + 10)
        clicked = run("--click", f"{sw},55", "--click-at", "1200")
        self.assertEqual(clicked["Daw.follow"], 0, f"the button switches it off: {clicked}")
        back = run("--var", "Daw.follow=0", "--click", f"{sw},55", "--click-at", "1200")
        self.assertEqual(back["Daw.follow"], 1, f"and on again: {back}")
        dragged = run("--drag", "420,200,60")
        self.assertEqual(dragged["Daw.follow"], 0,
                         f"and dragging the arrangement takes it off: {dragged}")

    def test_a_click_on_a_knob_locks_it_from_the_file(self) -> None:
        """A knob's click is its lock: red, and the song stops writing to it.

        The three strip controls are the same lists the song's own controllers
        write -- CC7 the fader, CC10 the pan, the wheel the pitch -- so a reader
        who has set one by hand is fighting the file for it every bar. The lock
        is the mute on that fight: the bit in `Mix.lock` makes `core.jsw` skip
        the controller, while the knob itself still turns.

        A *click* is the gesture, which is why the lock is decided on the release
        of a drag that never moved: a press that turns a knob cannot also lock it.
        """
        cc = lambda n, v, tick: dict(kind=4, chan=0, a=v, b=0, voice=0, len=0,
                                     tick=tick, track=0)
        events = [cc(7, 40, 0), dict(note_on(60), tick=8), dict(note_off(60), tick=16),
                  cc(7, 100, 60), dict(note_on(62), tick=64), dict(note_off(62), tick=72)]
        project = self._project("dawlock", events, ticks=400)

        def run(*args: str) -> dict:
            return self._run(project, 3, 30, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Mix.vol[1..3],Mix.lock[1..3],Mix.epoch")["vars"]

        free = run()
        self.assertEqual(free["Mix.vol[1..3]"][0], 100,
                         f"the file's second CC7 lands: {free}")

        locked = run("--click", "120,115", "--click-at", "600")
        self.assertEqual(locked["Mix.lock[1..3]"][0], 4,
                         f"a click on the fader locks the volume: {locked}")
        self.assertEqual(locked["Mix.vol[1..3]"][0], 40,
                         f"and the file's CC7 is ignored from then on: {locked}")

        # The pan and the pitch are the other two bits of the same byte.
        panned = run("--click", "169,115", "--click-at", "600")
        self.assertEqual(panned["Mix.lock[1..3]"][0], 1,
                         f"a click on the pan knob is the pan bit: {panned}")
        pitched = run("--click", "185,115", "--click-at", "600")
        self.assertEqual(pitched["Mix.lock[1..3]"][0], 2,
                         f"and on the pitch knob the pitch one: {pitched}")

        # A drag is not a click: turning a knob must not lock it, on either axis.
        turned = run("--dragx", "120,115,30")
        self.assertEqual(turned["Mix.lock[1..3]"][0], 0,
                         f"a dragged fader is not locked: {turned}")
        wiggle = run("--drag", "120,115,30")
        self.assertEqual(wiggle["Mix.lock[1..3]"][0], 0,
                         f"nor is one pulled the wrong way: {wiggle}")

    def test_the_channel_fader_follows_the_pointer_not_a_gear(self) -> None:
        """The handle is under the pointer while a channel fader is dragged.

        The first fader moved one MIDI step per four pixels of pointer travel,
        so the handle lagged behind the hand and the level a reader aimed at was
        not the level under the cursor. It is now the trough's own scale: the
        pointer's x between the two ends is the value, the way a mixer's fader
        cap works. The click is still the lock gesture -- a press that does not
        move must not also move the level -- so the test drags.
        """
        cc = dict(kind=4, chan=0, a=100, b=0, voice=0, len=0, tick=0, track=0)
        events = [cc, dict(note_on(60), tick=8), dict(note_off(60), tick=16)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("dawfader", events, ticks=64)

        def run(*args: str) -> dict:
            return self._run(project, 3, 30, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Mix.vol[1..3],Mix.lock[1..3],"
                                       "Daw.railW,Daw.side")["vars"]

        rest = run()
        x0 = rest["Daw.railW"] + 46
        x1 = rest["Daw.side"] - 38
        end = 80
        want = round((end - x0) * 127 / (x1 - x0))
        got = run("--dragx", "120,115,-40")
        self.assertAlmostEqual(got["Mix.vol[1..3]"][0], want, delta=1,
                               msg=f"the fader is at the pointer's x: {got}")
        self.assertEqual(got["Mix.lock[1..3]"][0], 0,
                         f"a dragged fader is not locked: {got}")

    def test_the_master_fader_is_geared_and_reads_in_decibels(self) -> None:
        """The master is one fader in dB, geared a quarter of the pointer.

        `Mix.master` is the gain in Scratch's own units -- the settings page's
        VOLUME is the same number -- and what the DAW shows is 20*log10 of it:
        +0.0 dB at 100, -6.0 at 50, -60.0 at the bottom. The whole range is
        sixty-six decibels over a hundred pixels, so a fader that kept up with
        the pointer would cross the useful part of it in eight -- the drag is
        geared to a quarter, and this checks the number that comes out.
        """
        events = [dict(note_on(60), tick=0, len=40), dict(note_off(60), tick=40)]
        project = self._project("dawmaster", events, ticks=400)

        def run(*args: str) -> dict:
            return self._run(project, 3, 30, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Mix.master,Daw.fL,Daw.fR,Daw.mHov")["vars"]

        rest = run()
        self.assertEqual(rest["Mix.master"], 100, f"a fresh player is at unity: {rest}")
        self.assertGreater(rest["Daw.fR"], rest["Daw.fL"],
                           f"the fader has a box at this stage: {rest}")

        # Twenty pixels left is a quarter of their worth: -3.1 dB, a gain of 0.70.
        down = run("--dragx", "800,27,-20")
        self.assertAlmostEqual(down["Mix.master"], 70, delta=4,
                               msg=f"a fifth of the way down is about -3 dB: {down}")

        # ... and the far end clamps at +6 dB rather than running away.
        up = run("--dragx", "800,27,120")
        self.assertAlmostEqual(up["Mix.master"], 199.5, delta=1,
                               msg=f"the top of the fader is +6 dB: {up}")

    def test_the_event_list_is_a_column_of_one_channel(self) -> None:
        """The list is part of the window, and it is one part's rows.

        Two claims, and both were the opposite before: the panel used to be
        dropped *over* the arrangement -- notes ran under it -- and it listed
        every channel at once, so a row's channel was the only thing that said
        which part it belonged to and two parts interleaved. Now the
        arrangement's right edge is the panel's left edge (`Daw.laneR` is the
        stage less the width the panel has claimed, `Daw.evOn`), and the channel
        is a piece of state: `,` and `.` walk it.
        """
        events = []
        for i in range(40):
            events.append(dict(note_on(60), tick=i * 8, chan=0))
            events.append(dict(note_on(67), tick=i * 8 + 4, chan=1))
            events.append(dict(note_off(60), tick=i * 8 + 4, chan=0))
            events.append(dict(note_off(67), tick=i * 8 + 8, chan=1))
        project = self._project("dawcols", events, ticks=400)

        def run(*args: str) -> dict:
            return self._run(project, 3, 20, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2",
                             *args,
                             "--vars", "Daw.events,Daw.evOn,Daw.laneR,Daw.evCh,"
                                       "Pte.wide,Daw.side")["vars"]

        shut = run()
        self.assertEqual(shut["Daw.evOn"], 0, f"no list, no width taken: {shut}")
        opened = run("--var", "Daw.events=1")
        self.assertGreater(opened["Daw.evOn"], 0, f"the list takes a column: {opened}")
        self.assertLess(opened["Daw.laneR"], shut["Daw.laneR"],
                        f"and the arrangement ends where it starts: {opened}")
        self.assertGreaterEqual(opened["Daw.laneR"], opened["Daw.side"],
                               f"the tracks column is not squeezed out: {opened}")
        # One channel, and a key that moves it.
        self.assertEqual(opened["Daw.evCh"], 1, f"the first part that plays: {opened}")
        # A key is pressed a third of a second in, so the run has to outlast it.
        # A key is pressed a third of a second in, so the run has to outlast it
        # -- and the menu has to be shut, because the menu owns the keyboard
        # while it is up and that is the whole point of `settingsPoll`.
        def keyed(key: str, ch: int) -> dict:
            return self._run(project, 3, 60, "--json", "--stage", "960x720",
                             "--var", "Home.open=0", "--var", "Daw.on=1",
                             "--var", "Set.view=2", "--var", "Daw.events=1",
                             "--var", f"Daw.evCh={ch}", "--keys", key,
                             "--vars", "Daw.evCh")["vars"]
        self.assertEqual(keyed("n", 1)["Daw.evCh"], 2, "`N` walks to the next part")
        # ... and back, wrapping: `prepare` puts the channel back to the first
        # part that plays, so the step before 1 is 16, not 0.
        self.assertEqual(keyed("p", 1)["Daw.evCh"], 16, "`P` walks back, and wraps")

    def test_the_language_page_can_show_chinese_before_the_lazy_fallback(self) -> None:
        """The 24 px UI face is what the language page has before Cjk.runs loads.

        The lazy fallback is deliberately not read until the reader chooses
        Chinese, but the language page is where they choose it. The UI face is
        inline and always present; this walks the settings page with an empty
        fallback and requires that face to decode, not the 8x one.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("ui-face", events, ticks=64, empty_cjk=True)
        got = self._run(project, 4, 30, "--var", "Set.lang=1", "--var", "Set.open=1",
                        "--vars", "Cjk.end,Cjk.runs")["vars"]
        self.assertGreater(got["Cjk.end"], 0,
                           f"the UI face never decoded: {got}")
        self.assertEqual(got["Cjk.runs"], [],
                         "the settings page must not need the lazy fallback")

    def test_the_settings_page_is_written_in_chinese_too(self) -> None:
        """Every page is, not just the menu: the cell terminal falls back.

        The settings page draws through the console's 8 x 15 cell face, which
        carries no Chinese at all. The fallback asks the page face for the
        character and advances two cells, so a translated label still lands in
        its own column -- and `Cjk.end` is the proof that a glyph was unpacked
        and drawn.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("zhsettings", events, ticks=64)

        got = self._run(project, 3, 20, "--json", "--stage", "960x720",
                        "--var", "Set.lang=1", "--var", "Set.open=1", "--var", "Set.dirty=1",
                        "--vars", "Cjk.end,Set.lang")["vars"]
        self.assertEqual(got["Set.lang"], 1, got)
        self.assertGreater(got["Cjk.end"], 30,
                           f"the settings labels were unpacked and drawn: {got}")

    def test_the_event_list_is_the_table_a_sequencer_writes(self) -> None:
        """The panel is an event list: tabs, filters, and eight columns of notes.

        The rows are the notes at and after the playhead, in the columns a
        sequencer writes them in -- lane, mute, position, status, channel, key,
        velocity, length -- and the velocity is the file's own, not a constant:
        a table whose fourth column is the same number for every row is a table
        of nothing.
        """
        events = []
        for i in range(6):
            events += [dict(note_on(60 + i), tick=i * 16, len=12, b=40 + i * 7),
                       dict(note_off(60 + i), tick=i * 16 + 12)]
        project = self._project("dawevents", events, ticks=128)
        got = self._run(project, 2, 20, "--json", "--stage", "960x720",
                        "--var", "Daw.on=1", "--var", "Set.view=2",
                        "--vars", "Song.notes,Note.vel,Note.chan,Note.key,Daw.seek,Daw.evW")["vars"]
        self.assertEqual(len(got["Note.vel"]), got["Song.notes"],
                         f"one velocity per note: {got}")
        self.assertEqual(got["Note.vel"][:6], [40, 47, 54, 61, 68, 75],
                         f"and it is the file's own: {got}")
        self.assertEqual(len(got["Note.key"]), got["Song.notes"], got)

    def test_the_zoom_reaches_a_track_taller_than_the_pane(self) -> None:
        """The vertical zoom goes to a track that fills the window, and past it.

        An arrange window is read at two extremes: the whole song at once, every
        part a thread -- and one part, big enough to see the shape of a phrase in
        it. A range that stops at five steps of five pixels is neither, so `zy`
        runs to sixteen and a row is `26 + 6 (zy - 1)` high: twenty-six pixels
        at the bottom, where a row is a name and a level, and a hundred and ten
        at fifteen, one track and the pane scrolls to the rest.
        """
        events = [dict(note_on(60 + i % 5, chan=i % 3), tick=i * 4, len=3) for i in range(30)]
        events += [dict(note_off(60 + i % 5, chan=i % 3), tick=i * 4 + 3) for i in range(30)]
        project = self._project("dawdeep", events, ticks=2048)

        def run(*args: str) -> dict:
            return self._run(project, 2, 20, "--json", "--stage", "480x360",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Daw.rowH,Daw.fit,Daw.viewSpan,Daw.zy,Daw.zx")["vars"]

        small = run("--var", "Daw.zy=1")
        self.assertEqual(small["Daw.rowH"], 26, f"the floor is 26 pixels: {small}")
        tall = run("--var", "Daw.zy=15")
        self.assertEqual(tall["Daw.rowH"], 110, f"fifteen steps is a tall track: {tall}")
        self.assertEqual(tall["Daw.fit"], 2, f"and two of them fill the pane: {tall}")
        self.assertEqual(tall["Daw.zy"], 15, tall)

        wide = run("--var", "Daw.zx=16")
        self.assertAlmostEqual(wide["Daw.viewSpan"], 128, delta=2,
                               msg=f"sixteen screens is an eighth of a bar a pixel: {wide}")

    def test_the_clip_draws_every_note_of_a_song_it_accepts(self) -> None:
        """A clip is the part, not a sample of it.

        The mark table used to be capped at 3,000 bars for the whole song, so the
        example song's 15,262 notes were drawn one in six -- a channel's clip was
        a scatter of unrelated notes, and the one thing an arrange window is read
        for, *which part is this*, was gone. The cap is now the DAW's own note
        limit (20,000), so a song it accepts is drawn whole: the stride is one
        and every note in the window is a mark. Drawing the whole example song
        measured 17% more pen strokes and the same frame rate as the sample did,
        which is why this is affordable.
        """
        events = []
        for i in range(600):
            events += [dict(note_on(48 + i % 24), tick=i * 4, len=3),
                       dict(note_off(48 + i % 24), tick=i * 4 + 3)]
        project = self._project("dawwhole", events, ticks=4096)

        got = self._run(project, 2, 24, "--json", "--stage", "960x720",
                        "--var", "Daw.on=1", "--var", "Set.view=2",
                        "--vars", "Song.notes,Daw.mkStep,Daw.mkN,Daw.rows")["vars"]
        self.assertEqual(got["Song.notes"], 600, got)
        self.assertEqual(got["Daw.mkStep"], 1, f"no thinning at any song size: {got}")
        self.assertEqual(got["Daw.mkN"], 600, f"every note is a mark: {got}")
        self.assertEqual(got["Daw.rows"], 1, got)

    def test_the_picture_keeps_the_same_notes_when_the_window_moves(self) -> None:
        """Panning the pane must not re-pick which notes are in the picture.

        The mark table has a cap (the DAW's note limit, so it never bites in
        practice); this run forces a small one to exercise the stride. While that
        stride was taken from the *window*, every pan changed how many notes the
        window held, the stride changed with it, and the picture boiled -- the
        notes flickered as the pointer dragged. Taken from the song, a note is
        either in the picture or not, edge to edge.
        """
        events = []
        for i in range(600):
            events += [dict(note_on(48 + i % 24), tick=i * 4, len=3),
                       dict(note_off(48 + i % 24), tick=i * 4 + 3)]
        project = self._project("dawpan", events, ticks=4096)

        def run(*args: str) -> dict:
            return self._run(project, 2, 24, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2",
                             "--var", "Daw.mkMax=200", *args,
                             "--vars", "Daw.mkStep,Daw.mkN,Daw.viewAt")["vars"]

        left = run("--var", "Daw.viewAt=0")
        right = run("--var", "Daw.viewAt=1024")
        self.assertGreater(left["Daw.mkStep"], 1, f"the cap thins the song: {left}")
        self.assertEqual(left["Daw.mkStep"], right["Daw.mkStep"],
                         f"and the stride is the song's, not the window's: {left} {right}")

    def test_the_track_header_follows_the_files_own_faders(self) -> None:
        """Volume and pan on a track are the file's CC7 and CC10, not a setting.

        The arrange window's channel strip is read-only in V5, but its *values*
        are live: `Mix.vol` and `Mix.pan` are written by the dispatcher from the
        controller events, so a song that rides its faders draws them moving.
        The strip is drawn from those two lists, and `Mix.epoch` -- bumped on
        every controller -- is in the repaint signature, so the movement reaches
        the screen instead of waiting for the next unrelated change.
        """
        events = [dict(note_on(60), tick=0, len=16), dict(note_off(60), tick=16)]
        project = self._project("dawmix", events, ticks=64)
        got = self._run(project, 2, 24, "--json", "--stage", "960x720",
                        "--var", "Daw.on=1", "--var", "Set.view=2",
                        "--vars", "Mix.vol[1..3],Mix.pan[1..3],Daw.rowH")["vars"]
        self.assertEqual(len(got["Mix.vol[1..3]"]), 3, f"a volume per channel: {got}")
        self.assertIn(got["Daw.rowH"], [26, 32, 38, 44, 50, 56, 62, 68, 74, 80,
                                        86, 92, 98, 104, 110, 116],
                      f"and a track tall enough for the strip: {got}")

    def test_a_track_pitch_knob_is_a_vertical_drag(self) -> None:
        """The round control on a track is turned by dragging it up or down.

        An angle has no end to fall off, which is why a mixer's pan and pitch
        are knobs and not faders -- and why the gesture is vertical: up is
        sharper, down is flatter. The value it writes is `Mix.pitch`, in MIDI's
        own bend numbers: -8192..+8191, where 4096 is a semitone, so the knob's
        two full semitones either way are the range every synth is born with and
        the wheel in the file speaks the same language.

        The tag is the other half: a twelve-pixel disc cannot say "+5461", so the
        number is drawn beside the arrangement while the pointer is on the knob
        -- and while the knob is *held*, because that is the moment the reader
        cannot see the needle move under their own hand.
        """
        events = [dict(note_on(60), tick=0, len=8), dict(note_off(60), tick=8)]
        project = self._project("dawknob", events, ticks=64)

        def run(*args: str) -> dict:
            return self._run(project, 3, 30, "--json", "--stage", "960x720",
                             "--var", "Daw.on=1", "--var", "Set.view=2", *args,
                             "--vars", "Mix.pitch[1..3],Mix.pan[1..3],Daw.knobRow,"
                                       "Daw.hovRow,Daw.tip,Daw.rowH")["vars"]

        rest = run()
        self.assertEqual(rest["Mix.pitch[1..3]"], [0, 0, 0],
                         f"a fresh song is in tune: {rest}")

        # The knob of the first track: x = the header's right edge less twelve,
        # y = the row's control line. Sixty pixels is the full swing, so forty
        # is two thirds of 8192.
        up = run("--drag", "184,115,-40")
        self.assertGreaterEqual(up["Daw.rowH"], 32,
                                f"the strip is drawn at this track height: {up}")
        self.assertAlmostEqual(up["Mix.pitch[1..3]"][0], 5461, delta=80,
                               msg=f"up is sharper: {up}")
        self.assertEqual(up["Mix.pitch[1..3]"][1], 0,
                         f"and only the track it was dragged on: {up}")

        down = run("--drag", "184,115,40")
        self.assertAlmostEqual(down["Mix.pitch[1..3]"][0], -5461, delta=80,
                               msg=f"down is flatter: {down}")

        # Held: the pointer has walked off the disc, so there is no hover -- and
        # the tag is still there, because the drag is.
        held = run("--drag", "184,115,-40", "--draghold")
        self.assertGreater(held["Daw.knobRow"], 0, f"the drag is live: {held}")
        self.assertEqual(held["Daw.hovRow"], 0, f"and the pointer has left it: {held}")
        self.assertEqual(held["Daw.tip"], "Pitch: +5461",
                         f"so the tag stays up with the value: {held}")

        # The range is MIDI's, clamps at its ends, and no further.
        far = run("--drag", "184,115,-200")
        self.assertEqual(far["Mix.pitch[1..3]"][0], 8191,
                         f"a long pull stops at +8191: {far}")

        # ... and the disc beside it is *pan*, on the same gesture: the reader
        # asked for a second knob rather than a mode, so both are round, both are
        # dragged, and the one on the left is the one that moves the sound across.
        panned = self._run(project, 3, 30, "--json", "--stage", "960x720",
                           "--var", "Daw.on=1", "--var", "Set.view=2",
                           "--drag", "169,115,-36",
                           "--vars", "Mix.pan[1..3],Mix.pitch[1..3],Daw.knobKind")["vars"]
        self.assertGreater(panned["Mix.pan[1..3]"][0], 40,
                           f"up is to the right: {panned}")
        self.assertEqual(panned["Mix.pitch[1..3]"][0], 0,
                         f"and the knob beside it is not the pitch one: {panned}")

    def test_every_arrange_row_maps_the_same_keys(self) -> None:
        """A note's height means its pitch, not its rank inside the part.

        A row used to stretch its own lowest and highest key across the strip,
        which drew the same note at a different height on every track -- and the
        reader's part with three pitches filled a row while the one with two
        octaves was a sliver. The range is the piano's own A0..C8, and a file
        that leaves it widens every row to MIDI's 0..127.
        """
        inside = [dict(note_on(60), tick=0, len=8), dict(note_off(60), tick=8),
                  dict(note_on(72, 1), tick=0, len=8), dict(note_off(72, 1), tick=8)]
        project = self._project("dawkrange", inside, ticks=64)
        got = self._run(project, 3, 20, "--json", "--stage", "960x720",
                        "--var", "Daw.on=1", "--var", "Set.view=2",
                        "--vars", "Daw.kLo,Daw.kHi,Daw.rowK0[1..2],Daw.rowK1[1..2]")["vars"]
        self.assertEqual((got["Daw.kLo"], got["Daw.kHi"]), (21, 108),
                         f"a song inside the keyboard gets the keyboard: {got}")
        self.assertEqual(got["Daw.rowK0[1..2]"], [21, 21],
                         f"and every row is given it: {got}")
        self.assertEqual(got["Daw.rowK1[1..2]"], [108, 108], got)

        # A note below A0 is outside the keyboard, so the whole arrangement takes
        # MIDI's 0..127 and that note can be drawn where it sits instead of being
        # clamped to the bottom of the strip.
        outside = [dict(note_on(15, 9), tick=0, len=8), dict(note_off(15, 9), tick=8)]
        low = self._project("dawkrange2", outside, ticks=64)
        wide = self._run(low, 3, 20, "--json", "--stage", "960x720",
                         "--var", "Daw.on=1", "--var", "Set.view=2",
                         "--vars", "Daw.kLo,Daw.kHi")["vars"]
        self.assertEqual((wide["Daw.kLo"], wide["Daw.kHi"]), (0, 127),
                         f"a note off the keyboard widens the rows: {wide}")

    def test_the_menu_offers_a_language_and_takes_the_answer(self) -> None:
        """The globe on the menu opens a full page, and OK is what applies it.

        The screen is a *page*, not a window over the menu: a first-run question
        is asked once and owns the screen while it is up. What it changes is
        `Set.lang`, which the menu reads -- so the proof that the answer was
        taken is the menu behind it, in the other language.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("homelang", events, ticks=64)

        def run(*args: str) -> dict:
            return self._run(project, 4, 30, "--json", "--home", "--stage", "960x720",
                             "--keygap", "900", *args,
                             "--vars", "Home.page,Home.lang,Set.lang,Home.globe")["vars"]

        opened = run("--keys", "g")
        self.assertEqual(opened["Home.page"], 3, f"the globe opens the page: {opened}")
        self.assertEqual(opened["Home.lang"], opened["Set.lang"],
                         f"and starts on the language in force: {opened}")

        taken = run("--keys", "g,ArrowDown,Enter")
        self.assertEqual(taken["Home.page"], 0, f"OK closes it: {taken}")
        self.assertEqual(taken["Set.lang"], 1,
                         f"and the answer is the one chosen: {taken}")

        kept = run("--keys", "g,Enter")
        self.assertEqual(kept["Set.lang"], 0,
                         f"Enter on the language already set leaves it alone: {kept}")

        # The pointer route: the globe is a band at the bottom left of the menu.
        clicked = run("--click", "100,678")
        self.assertEqual(clicked["Home.page"], 3,
                         f"and the globe answers a click: {clicked}")

    def test_the_filter_page_answers_a_black_midi(self) -> None:
        """A black MIDI is asked how much to drop, on the layer, with three answers.

        The question used to be a `Sensing.ask` box with two ("Pre-calculate
        useless notes? [yn]"), which could not say what either answer meant and
        could not offer the third one at all -- "also drop the notes it can never
        sound" is a different promise from "drop the decoration", and it is the
        one that makes the picture stop being the file. So the box is gone: the
        load screen turns into a page, the cursor is an answer, and `Enter` takes
        it. This presses Down twice from `Filter Normally` and expects
        `Filter Aggressively` to have been recorded -- and the pass to have
        finished, since a page left on "filtering" never says the load worked.
        """
        events = [dict(note_on(60 + i), tick=0) for i in range(4)]
        events += [dict(note_off(60 + i), tick=8) for i in range(4)]
        project = self._project("menu-filter", events)
        tiny = self.dir / "tiny.hex"
        tiny.write_text("4D546864000000060000000101E0"
                        "4D54726B0000000C"
                        "00903C4008803C4000FF2F00")

        # The parse paces its four steps at a quarter second each, so the page is
        # only up after about a second: the taps that answer it come later than
        # that (`--keygap`), and the first two are the menu's own.
        result = self._run(project, 8, 30, "--home", "--answer", str(tiny),
                           "--var", "Player.black=1", "--var", "Player.blackNotes=1",
                           "--keygap", "1800",
                           "--keys", "ArrowDown,Enter,ArrowDown,Enter")
        page = result["settings"][0]
        self.assertEqual(page["filterMode"], 2,
                         f"the third answer must have been taken: {result}")
        self.assertEqual(page["homeLoad"], 1,
                         f"and the load must report itself finished: {result}")
        self.assertEqual(page["homePage"], 2, f"still on the load screen: {result}")

    def test_the_tick_rate_does_not_depend_on_the_frame_rate(self) -> None:
        """A tick shorter than a frame has to be caught up, not waited for."""
        events = []
        for i in range(400):          # a long enough stream to average over
            events.append(dict(note_on(60 + i % 24), tick=i))
            events.append(dict(note_off(60 + i % 24), tick=i + 4))
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("clock", events)

        for fps in (60, 30):
            result = self._run(project, 4, fps)
            self.assertAlmostEqual(
                result["ticksPerSecond"], TICKS_PER_SECOND,
                delta=TICKS_PER_SECOND * 0.12,
                msg=f"at {fps} fps: {result}",
            )

    def test_the_screen_is_measured_and_the_view_scales_to_it(self) -> None:
        """The stage is measured with `touching edge`, not assumed 480 x 360.

        The picture is drawn for 640 x 480 and no larger: a bigger window shows
        more stage, not a bigger piano, and the scene hangs from the bottom edge
        so the keys stay on the floor of it. The text never scales at all -- a
        bigger window gets more cells, not bigger letters.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("screen", events)

        result = self._run(project, 1, 60, "--stage", "960x720")
        screen = result["screen"][0]
        # The probe runs with the project's `fencing:false`, so the 2 x 2
        # probe reaches the edge itself and the two-pixel correction lands on
        # 962; the packaged player fences the probe one pixel inside and lands
        # on 960. Both are past 640 x 480, so both clamp to the same scale.
        self.assertIn((screen["w"], screen["h"]), ((960, 720), (962, 722)), result)
        self.assertEqual(screen["measured"], 1, result)
        self.assertAlmostEqual(screen["sx"], 4 / 3, delta=0.01, msg=result)
        self.assertAlmostEqual(screen["sy"], 4 / 3, delta=0.01, msg=result)
        # 720 - 4/3 * 360 pixels of stage above the picture, split in two.
        self.assertAlmostEqual(screen["oy"], (screen["h"] - 480) / -2, delta=1, msg=result)
        self.assertEqual(screen["ui"], 1, result)
        self.assertEqual(screen["fov"], 150, result)

        capped = self._run(project, 1, 60, "--stage", "960x720", "--fov", "400")
        # fov^2/180 * sy is the key line's distance below the centre; it has to
        # stay inside the half-stage (360), with the eight-pixel margin.
        self.assertLessEqual(capped["screen"][0]["fov"], 179, capped)

    def test_black_midi_mode_does_not_choose_the_sound_source(self) -> None:
        """BLACK MIDI mode buys headroom; it does not pick the instrument.

        A dense file cannot afford a release ramp and a retrigger on every note,
        nor a voice budget of 1200, nor a slot thirty semitones from the note --
        but *which* machine sounds the note is SOUND MODE's business, not the
        mode's. The instrument trace separates the two: DEFAULT plays the sample
        bank and never reaches `midiSetInstrument`; SCRATCH does.
        """
        events = [dict(note_on(60 + i % 12), tick=i * 4) for i in range(40)]
        events += [dict(note_off(60 + i % 12), tick=i * 4 + 2) for i in range(40)]
        # One note past the top of the keyboard. The range is the bank's, not a
        # guess at A0..C8, so 130 is *not* dropped by default -- but a range a
        # user narrows with `Player.blackHi` must skip instead of transposing
        # the note into a chirp.
        events.append(dict(note_on(130), tick=100))
        events.append(dict(note_off(130), tick=104))
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("black", events)

        bank = self._run(project, 3, 30, "--var", "Player.black=0")
        self.assertEqual(bank["settings"][0]["black"], 0, bank)
        self.assertEqual(bank["instruments"], [],
                         f"the sample bank must not call the extension: {bank}")

        black = self._run(project, 3, 30, "--var", "Player.black=1")
        self.assertEqual(black["settings"][0]["black"], 1, black)
        self.assertEqual(black["instruments"], [],
                         f"black mode on the sample bank must not switch source: {black}")
        self.assertGreater(black["notesPlayed"], 20, black)
        self.assertGreater(black["peakClones"], 0,
                           f"the bank needs a clone to carry a note: {black}")
        # Narrowed to C8, the note above it is counted and dropped.
        narrow = self._run(project, 3, 30, "--var", "Player.black=1",
                           "--var", "Player.blackHi=108")
        self.assertGreaterEqual(narrow["skipped"], 1, narrow)

        scratch = self._run(project, 3, 30, "--var", "Player.black=1",
                            "--var", "Set.sound=1")
        self.assertEqual(scratch["instruments"], [1],
                         f"SOUND MODE still chooses the extension: {scratch}")

    def test_black_midi_mode_draws_a_stride_of_a_crowded_window(self) -> None:
        """The picture is bounded by notes, not by however many are falling.

        Pi.mid puts tens of thousands of notes between the horizon and the keys
        at once; drawing them all is half a million pen strokes a second and a
        slideshow. BLACK MIDI mode draws one in `seen / drawMax` instead, so the
        cost is flat and the picture keeps its density.
        """
        events = [dict(note_on(40 + i % 48), tick=i) for i in range(600)]
        events += [dict(note_off(40 + i % 48), tick=i + 8) for i in range(600)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("crowd", events)

        plain = self._run(project, 2, 30, "--var", "Player.black=0",
                          "--vars", "Piano.stride,Piano.seen")
        self.assertEqual(plain["vars"]["Piano.stride"], 1, plain)

        strided = self._run(project, 2, 30, "--var", "Player.black=1",
                            "--var", "Piano.drawMax=20",
                            "--vars", "Piano.stride,Piano.seen")
        # The stride is the thing to check, not the stroke count: a frame's
        # paper, keys and HUD cost more strokes than this song's notes do, so
        # thinning the notes moves the total by a couple of percent and a
        # threshold there would measure the HUD. What has to hold is that the
        # crowd *is* thinned -- by the power of two that brings the window down
        # to `drawMax`, and no more than twice that.
        page = strided["settings"][0]
        self.assertGreater(page["window"], 20, f"the crowd is in the window: {page}")
        self.assertGreater(page["stride"], 1, strided)
        self.assertGreaterEqual(page["stride"] * 20, page["window"],
                                f"the stride must cover the window: {page}")
        self.assertLessEqual(page["stride"], 2 * page["window"] / 20,
                             f"... and not thin it away: {page}")
        # ... and it has to *settle*. `1 in N` is a modulo, so a stride that is
        # recomputed from the frame is a different subset every frame and the
        # notes flicker at the frame rate. Two seconds is five censuses, so a
        # stride that has found its answer and stopped is what a still picture
        # looks like.
        self.assertLessEqual(page["strideHits"], 2,
                             f"the stride would not settle: {page}")
        self.assertLessEqual(strided["strokes"][0], plain["strokes"][0] * 1.1,
                             f"the stride cost more than drawing everything: "
                             f"{strided['strokes']} vs {plain['strokes']}")

    def test_a_chord_past_the_clone_cap_does_not_strand_a_voice(self) -> None:
        """300 clones is the cap; the 301st note must not be counted as sounding.

        Before the cap was respected, `Player.voices` climbed to the size of the
        chord and stayed there, which pinned every later release to the shortest
        fade. A note owns its clone (voice.inc.jsw), so the count and the clone
        count both have to come back to zero.
        """
        events = [dict(note_on(40 + i % 40), tick=0) for i in range(400)]
        events += [dict(note_off(40 + i % 40), tick=20) for i in range(400)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("cluster", events)

        result = self._run(project, 4, 30)
        self.assertLessEqual(result["peakClones"], 300, result)
        # The clone counts itself, so a clone the platform refuses is not counted
        # -- the voice count can never claim more notes than the VM is playing.
        self.assertLessEqual(result["peakVoices"], result["peakClones"], result)
        self.assertEqual(result["finalVoices"], 0,
                         f"the voice count must come back to zero: {result}")
        self.assertEqual(result["finalClones"], 0, result)

    def test_the_settings_page_opens_and_the_arrows_change_a_value(self) -> None:
        """`s`, two downs to FOV, one right: +10, and the page is still up.

        The page is a terminal screen driven from the keyboard, so the keys are
        pressed at it here rather than the values being read back from a
        screenshot nobody can look at in a test.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("page", events)

        result = self._run(project, 3, 30, "--keys", "s,ArrowDown,ArrowDown,ArrowRight")
        page = result["settings"][0]
        self.assertEqual(page["open"], 1, result)
        self.assertEqual(page["cursor"], 3, result)
        self.assertEqual(page["fov"], 160, f"right must add 10: {result}")

        # The version the page draws is *derived* from the flags in version.jsw:
        # bumping a release edits that file only, so this asserts the name
        # against the flags rather than against "V5.2 Beta 1".
        if page["verRelease"] == 1:
            want = f"V{page['verNum']} Release"
        else:
            want = f"V{page['verNum']} Beta {page['verBeta']}"
        self.assertEqual(page["verName"], want, result)

    def test_the_page_is_four_sections_and_scrolls_to_its_last_row(self) -> None:
        """The rows are one list cut into four sections, and the pane scrolls.

        Seventeen rows are taller than the 244 pixels the pane has, so "the
        cursor went to the last row" and "the reader can see the last row" are
        two different claims: the second one is `Set.scroll`, and it only moves
        when the row it must show is outside the viewport. The `.` and `,` keys
        cross a section at a time -- four of them either way, wrapping at both
        ends -- which is also the check that the sections are contiguous runs.

        TRANSPORT is last because it was added last: Repeat and Speed are the
        two rows about time itself, and appending them kept every row above them
        at the number it already had.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("sections", events)

        # `.` twice from the top: VIEW -> PLAY -> SOUND, whose first row is 12.
        result = self._run(project, 3, 30, "--keys", "s,Period,Period")
        page = result["settings"][0]
        self.assertEqual(page["cursor"], 12, result)
        # The jump brings its row into view: row 12 is 330 px down a 244 px pane.
        self.assertEqual(page["scroll"], 11 * 30 + 30 - (322 - 78), result)

        # ... and once more reaches TRANSPORT, whose first row is 16.
        result = self._run(project, 3, 30, "--keys", "s,Period,Period,Period")
        self.assertEqual(result["settings"][0]["cursor"], 16, result)

        # `,` from the top wraps backwards into the last section.
        result = self._run(project, 3, 30, "--keys", "s,Comma")
        self.assertEqual(result["settings"][0]["cursor"], 16, result)

        # Sixteen downs walk the whole list; the last row does not fit, so the
        # pane has to have scrolled by then. Five seconds, not four: the pane
        # glides for a fifth of a second after the last key, and the glide is
        # timed on the wall clock -- the reader sees it, the probe has to wait
        # for it.
        result = self._run(project, 5, 30, "--keys", "s" + ",ArrowDown" * 16)
        page = result["settings"][0]
        self.assertEqual(page["cursor"], 17, result)
        # 17 rows of 30 px in a 244 px pane: the offset that shows row 17. The
        # pane glides to it over a few frames, so the value is sampled on its way
        # in -- within a pixel of the target is "it got there".
        self.assertAlmostEqual(page["scroll"], 17 * 30 - (322 - 78), delta=1.0, msg=result)

    def test_a_section_tab_is_clickable(self) -> None:
        """A tab the keyboard can reach must be a tab the pointer can reach.

        The sidebar names four sections at 88 + 26 a row, and the click used to
        have its own copy of that geometry with the count hard-coded to three --
        so TRANSPORT was drawn, reachable with `,` / `.`, and dead under the
        pointer. Two implementations of one layout is the bug; this test asks
        the pointer the same question the keyboard is asked.

        At the 480 x 360 design size a canvas pixel is a design pixel, so the
        y of each name's middle is 99, 125, 151 and 177.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("tabs", events)
        for y, cursor in ((99, 1), (125, 6), (151, 12), (177, 16)):
            result = self._run(project, 2.5, 30, "--json", "--keys", "s",
                               "--click", f"60,{y}", "--click-at", "1500",
                               "--vars", "Set.cursor")
            self.assertEqual(result["vars"]["Set.cursor"], cursor,
                             f"the tab at y={y} is the section whose first row is {cursor}: "
                             f"{result['vars']}")
        # ... and the gap between two names is not a click on either of them.
        result = self._run(project, 2.5, 30, "--json", "--keys", "s",
                           "--click", "60,190", "--click-at", "1500",
                           "--vars", "Set.cursor")
        self.assertEqual(result["vars"]["Set.cursor"], 1,
                         f"below the last name the cursor stays: {result['vars']}")

    def test_enter_types_a_number_into_a_row(self) -> None:
        """The FOV row is a number, so Enter edits it and Enter keeps the number.

        The value controls are pointer-only by nature -- the pencil is drawn, not
        a key -- but a keyboard route to the same thing is what makes the field
        testable without a browser, and it is the gesture a reader expects: Enter
        on a number edits it, Enter again takes it. `ArrowDown` twice from the top
        is FOV (VIEW is rows 1 to 5), and the probe presses each key a quarter of
        a second apart so the page sees one press at a time.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("typed", events)
        result = self._run(project, 4, 30, "--keys",
                           "s,ArrowDown,ArrowDown,Enter,2,0,0,Enter")
        page = result["settings"][0]
        self.assertEqual(page["open"], 1, f"the page must still be up: {result}")
        # 200 is over the FOV cap: a key's front edge is `fov^2/180` below the
        # centre and has to stay on the stage, which on 480 x 360 is 175. The
        # field commits through the same clamp the arrows use, so this is both
        # "the typed number landed" and "the row's limit is real".
        self.assertEqual(page["fov"], 175, f"the typed number must land and clamp: {result}")
        self.assertEqual(page["cursor"], 3, result)

    def test_space_flips_a_switch_and_s_closes_the_page(self) -> None:
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("switch", events)

        # open, down x11 to SOUND MODE -- the page is three sections in order
        # (VIEW 1-5, PLAY 6-11, SOUND 12-15) and SOUND MODE is the first row of
        # the last one -- space, then s to hide it again
        result = self._run(project, 4, 30, "--keys",
                           "s" + ",ArrowDown" * 11 + ",Space,s")
        page = result["settings"][0]
        self.assertEqual(page["sound"], 1, f"space must flip the mode: {result}")
        self.assertEqual(page["open"], 0, f"the second s must close it: {result}")
        self.assertEqual(page["horizon"], 250, "the page must not touch what it did not select")

    def test_scratch_sound_mode_plays_notes_and_keeps_time(self) -> None:
        """SOUND MODE = SCRATCH hands the note to the music extension instead.

        The two blocks it uses are the extension's hidden MIDI ones, which do
        the GM folding inside the VM; if they were not in the project the mode
        would silently play nothing, so the opcodes are checked as well as the
        behaviour.

        The clone is still created, and that is the point: `play note for beats`
        is a *waiting* block, so calling it from the clock's dispatch loop (which
        is what the first attempt did) re-executes it inside the same frame for
        the note's whole length and the project stops keeping time. The clone has
        a thread that can wait, so the wait costs nothing and the clone's
        lifetime becomes the note's lifetime. The tick rate is the measurement
        that would have caught the spin.
        """
        events = [dict(kind=2, chan=0, a=24, b=0, voice=0, len=0, track=0, tick=0)]
        for i in range(40):
            events.append(dict(note_on(60 + i % 12), tick=i * 8))
            events.append(dict(note_off(60 + i % 12), tick=i * 8 + 4))
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("native", events)

        # SOUND MODE is row 12: eleven downs from the top of the page.
        result = self._run(project, 6, 30, "--keys",
                           "s" + ",ArrowDown" * 11 + ",Space,s")
        page = result["settings"][0]
        self.assertEqual(page["sound"], 1, result)
        self.assertGreater(result["notesPlayed"], 5, result)
        # One clone per *sounding* note, not one per note in the song: the notes
        # are 8 ticks apart and last 4, so the count never gets near 40.
        self.assertLess(result["peakClones"], 10,
                        f"SCRATCH mode should hold a few voices, not the song: {result}")
        # The clock has to keep the song's rate while the extension plays. A
        # spin inside `play note for beats` shows up here first.
        self.assertAlmostEqual(result["ticksPerSecond"], TICKS_PER_SECOND,
                               delta=TICKS_PER_SECOND * 0.2, msg=str(result))

        with zipfile.ZipFile(project) as archive:
            project_json = json.loads(archive.read("project.json"))
        opcodes = {block.get("opcode") for target in project_json["targets"]
                   for block in target["blocks"].values() if isinstance(block, dict)}
        self.assertIn("music_midiSetInstrument", opcodes)
        self.assertIn("music_midiPlayDrumForBeats", opcodes)

        # The extension's `midiSetInstrument` takes a ONE-based GM number: it
        # subtracts 1 and then maps through its own table, so a 0-based program
        # landed one place low -- program 0 (Acoustic Grand) became -1, missed
        # the table and wrapped to the Synth Pad oscillator, which is the square
        # wave this mode used to play for a piano. The song asks for program 24.
        self.assertEqual(result["instruments"], [25],
                         f"SCRATCH mode asked the extension for {result['instruments']}")

    def test_the_second_green_flag_draws_the_keyboard_again(self) -> None:
        """Pressing the green flag twice has to repaint, not only the first time.

        The repaint gate compares `Sensing.timer()` with the timer value of the
        last frame (`Piano.drawn`). The green flag restarts the project timer at
        zero but leaves that variable holding the *previous* run's value, so the
        gate sat subtracting a larger number from a smaller one: the pen layer
        was erased and nothing was drawn over it until the timer caught up --
        which, after a song, is minutes.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8)]
        project = self._project("twice", events)

        result = self._run(project, 2, 30, "--twice")
        first, second = result["strokes"]
        self.assertGreater(first, 0, f"the first run drew nothing: {result}")
        self.assertGreater(second, first * 0.5,
                           f"the second green flag did not repaint: {result}")

    def test_every_note_is_played_until_the_clone_budget(self) -> None:
        """There is no musical filter; only the clone budget can drop a note.

        The player used to thin quiet notes once the mix was crowded, using
        scratch PFA's `velocity x seconds` energy rule. That rule is wrong for a
        black MIDI at exactly the density it was meant to help: it removes real
        notes from the passages that are hardest to hear. So a chord of quiet
        one-tick notes -- the shape the rule dropped -- has to be played in full,
        and a chord past `Player.maxVoices` is the only thing that loses notes.
        """
        events = []
        for k in range(200):                       # quiet and one tick long
            key = 24 + k % 60
            events.append(dict(note_on(key), tick=0, len=1, b=20))
            events.append(dict(note_off(key), tick=1))
        for k in range(1250):                      # past the budget of 1200
            key = 30 + k % 40
            events.append(dict(note_on(key), tick=100, len=20))
            events.append(dict(note_off(key), tick=120))
        events.append(dict(note_on(90), tick=200, len=2))
        events.append(dict(note_off(90), tick=202))
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("unfiltered", events, tempo=480)

        result = self._run(project, 2.5, 60)
        self.assertEqual(result["notesPlayed"], 1451, result)
        # 1250 asked for a clone, 1200 of them could have one.
        self.assertEqual(result["skipped"], 50, result)
        self.assertEqual(result["peakVoices"], 1200, result)
        self.assertLessEqual(result["peakClones"], 1200, result)

    def test_the_clock_stops_on_the_bar_that_contains_the_end(self) -> None:
        """The song ends on a bar line, not on its last event.

        A file's last note is almost never on a bar, and the picture is a grid of
        bars: stopping on the event leaves a half-drawn bar at the top of the
        roll, and the ruler's 100% would point at a place the grid does not have.
        `prepare` rounds the end up to the bar that contains it, and the clock
        stops there.

        A song whose last event is at tick 520 is eight bars and an eighth:
        without the rounding the clock stops at 520, with it at 576.
        """
        events = [dict(note_on(60), tick=480), dict(note_off(60), tick=496),
                  dict(note_on(62), tick=512), dict(note_off(62), tick=520)]
        project = self._project("endbar", events)
        result = self._run(project, 5, 60, "--seek", "505",
                           "--dump", "Tick.active", "--dump", "Tick.tick")
        dump = result["dump"]
        self.assertEqual(dump["Tick.tick"], 576, f"the eighth bar is played out: {dump}")
        self.assertEqual(dump["Tick.active"], 0, f"and then the clock stops: {dump}")

    def test_a_key_is_lit_only_while_the_score_says_its_note_sounds(self) -> None:
        """A key must go dark when its note ends, even across a stall.

        The keyboard is redrawn from `Piano.end` -- the tick each key's note
        ends at -- rather than from note-on/note-off counters, because a seek
        moves the cursor past the note-offs of the notes that were down and a
        count then left those keys lit for the rest of the song (visible as keys
        that stay coloured under no falling note). So: every key the player
        lights has to be one the song says is sounding, with and without a stall
        that forces the resync path.
        """
        events = []
        for i in range(400):                       # long enough to stall inside
            events.append(dict(note_on(48 + i % 24), tick=i * 6, len=10))
            events.append(dict(note_off(48 + i % 24), tick=i * 6 + 10))
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("lights", events)

        def sounding_at(tick: int) -> set[int]:
            """The keys the song itself has on the keyboard at `tick`."""
            ended = {}
            for event in events:
                if event["tick"] > tick:
                    break
                if event["kind"] == 0:
                    ended[event["a"]] = max(ended.get(event["a"], 0), event["tick"] + event["len"])
            return {key for key, end in ended.items() if end >= tick}

        for stall, exact in ((0, True), (2, False)):
            with self.subTest(stall=stall):
                result = self._run(project, 2, 30, "--lights", "--stall", str(stall))
                frames = result["lights"][0]
                self.assertGreater(len(frames), 20, result)
                for tick, lit in frames:
                    if tick == 0:
                        continue
                    wanted = sounding_at(tick)
                    extra = sorted(set(lit) - wanted)
                    self.assertEqual(extra, [], f"key {extra} stayed lit at tick {tick} with no note")
                    if exact:
                        # Without a stall every event is dispatched, so the two
                        # have to agree exactly, not just in one direction.
                        self.assertEqual(sorted(lit), sorted(wanted),
                                         f"wrong lights at tick {tick}")

    def test_a_bend_reaches_the_note_that_is_already_sounding(self) -> None:
        """The pitch of a sounding note has to follow the wheel, not stay where it began.

        Scratch keeps sound effects on the *target*, and the engine re-syncs a
        player that is already running when they change (`SoundBank.setEffects`
        walks the live players of that target), so a `set effect` mid-note is
        audible. The player only sends it because the core broadcasts `retune`
        when `Mix.epoch` moves; the voice parks on its own end and has no loop
        of its own. This runs a note held for 64 ticks with the wheel pulled
        fully down at the halfway point and reads the pitches the voice handed
        the engine.
        """
        events = [
            dict(note_on(60), tick=0, len=64),
            dict(kind=3, chan=0, a=-8192, b=0, voice=0, len=0, track=0, tick=32),
            # The clock stops with the last event, and a stopped clock stops the
            # voices with it -- so the song has to outlast the note for the note
            # to be bent while it sounds.
            dict(kind=3, chan=0, a=0, b=0, voice=0, len=0, track=0, tick=70),
        ]
        project = self._project("bend", events)
        result = self._run(project, 1.6, 30, "--pitch")

        trace = {key: values for key, values in result["pitch"][0] if key > 0}
        self.assertEqual(len(trace), 1, f"expected one voice, got {result['pitch']}")
        pitches = next(iter(trace.values()))
        # Nothing shifts the note at its own key, so it starts at 0 tenths; a
        # full downward wheel is -2 semitones at the default range of 2. A
        # converter or loader stores the wheel already centred, so -8192 is the
        # bottom of its travel, not 0.
        self.assertEqual(pitches, [0, -20],
                         f"the bend did not reach the sounding note: {result['pitch']}")

    def test_a_sounding_note_can_be_retuned(self) -> None:
        """A bend has to reach the note that is already playing.

        Both halves of that are invisible without audio, so they are checked on
        the build itself: every sound sprite's `_done` has to start at 0 -- it
        is set to 1 when a note ends and the retune handler ignores finished
        voices, so an initial 1 makes every clone born finished and locks the
        pitch to whatever the note started with -- and every sound sprite has to
        carry the `retune` broadcast hat that the core broadcasts on a bend.
        `_done` used to compile to 1: the first `=` in document order sets a
        variable's initial value, and the only one was the `_done = 1` at the end
        of the note.
        """
        project = self._project("retune", [dict(note_on(60), tick=0), dict(note_off(60), tick=16)])
        with zipfile.ZipFile(project) as archive:
            targets = json.loads(archive.read("project.json"))["targets"]
        sounds = [t for t in targets if t["name"].startswith("synth.")]
        self.assertTrue(sounds)
        for target in sounds:
            variables = {v[0]: v[1] for v in target["variables"].values()}
            self.assertEqual(variables.get("_done"), 0,
                             f"{target['name']} is born finished, so it never retunes")
            hats = [b["fields"]["BROADCAST_OPTION"][0] for b in target["blocks"].values()
                    if isinstance(b, dict) and b.get("opcode") == "event_whenbroadcastreceived"]
            self.assertIn("retune", hats, f"{target['name']} ignores the retune broadcast")

    def test_the_master_volume_knob_reaches_a_note_that_is_already_sounding(self) -> None:
        """VOLUME is row 13, and turning it down has to quiet a note already playing.

        Everything else on the page only changes what the *next* note or frame
        looks like; this row is a fader, and a fader that only affects the next
        note is not a fader. The voice sends `set volume to` at note-on and again
        on every `retune`, and `SoundBank.setEffects` re-syncs the live player, so
        the second number the engine is handed is the proof -- there is no audio
        to listen to here.

        The page is driven from the keyboard: `s` opens it, twelve downs put the
        cursor on VOLUME, and two lefts take 100 down to 90.
        """
        events = [
            dict(note_on(60), tick=0, len=400),
            # The clock stops with its last event and a stopped clock stops the
            # voices, so the song has to outlast the note for the note to still
            # be sounding while the keys are pressed -- and the walk down the
            # page is twelve rows at a quarter second each.
            dict(note_off(60), tick=440),
        ]
        project = self._project("fader", events)
        result = self._run(project, 6, 30, "--mix", "--keys", "s" + ",ArrowDown" * 12 + ",ArrowLeft,ArrowLeft")

        page = result["settings"][0]
        self.assertEqual(page["open"], 1, result)
        self.assertEqual(page["cursor"], 13, result)
        self.assertEqual(page["master"], 90, f"two lefts must take 100 to 90: {result}")

        volumes = self._mix(result, "volume")
        self.assertEqual(len(volumes), 1, f"expected one voice: {result['mix']}")
        values = next(iter(volumes.values()))
        # Velocity 100 squared, the player's opening CC7 of 100 (MIDI-ish, not
        # 127), and the font's own trim `Piano.noteGain`: (100/127)^2 *
        # (100/127) * 100 * 1.1 = 53.7, and 90% of that is 48.3. The run
        # outlasts the note on purpose, so the trace ends in the release ramp --
        # hence a membership test for the two values that matter, not first/last.
        start = (100 / 127) ** 2 * (100 / 127) * 100 * NOTE_GAIN
        self.assertAlmostEqual(values[0], start, delta=0.2,
                              msg=f"the note started at the wrong volume: {values}")
        self.assertTrue(any(abs(value - start * 0.9) < 0.2 for value in values),
                        f"the fader did not reach the sounding note: {values}")

    def test_the_master_pan_knob_reaches_a_note_that_is_already_sounding(self) -> None:
        """PAN is row 14; two rights take a centred note to R20.

        The song has no per-note pan (there is no such column in the event
        stream), so a pan that only worked at note-on would be a knob that did
        nothing at all to anything already playing. The channel's own CC10 is
        added to it rather than replacing it, which is what makes this an offset
        instead of a second, competing control.
        """
        events = [
            dict(note_on(60), tick=0, len=400),
            dict(note_off(60), tick=440),
        ]
        project = self._project("panner", events)
        result = self._run(project, 6, 30, "--mix", "--keys",
                           "s" + ",ArrowDown" * 13 + ",ArrowRight,ArrowRight")

        page = result["settings"][0]
        self.assertEqual(page["cursor"], 14, result)
        self.assertEqual(page["pan"], 20, f"two rights must give R20: {result}")

        pans = self._mix(result, "pan")
        self.assertEqual(len(pans), 1, f"expected one voice: {result['mix']}")
        values = next(iter(pans.values()))
        self.assertEqual(values[0], 0, f"a centred note starts at 0: {values}")
        self.assertEqual(values[-1], 20,
                         f"the pan did not reach the sounding note: {values}")

    def test_the_master_pitch_knob_reaches_a_note_that_is_already_sounding(self) -> None:
        """PITCH is row 15, in tenths of a semitone like every other pitch.

        One right is one tenth: the row is how a song is tuned to a recording,
        and a whole semitone a press jumps straight past the pitch it wants. It
        is applied as an *offset* to the note's own key though, so it composes
        with the wheel instead of fighting it: the voice adds `_semis`, the bend
        and the master, in that order, and the clamp happens on the total.
        """
        events = [
            dict(note_on(60), tick=0, len=400),
            dict(note_off(60), tick=440),
        ]
        project = self._project("transpose", events)
        result = self._run(project, 6, 30, "--mix", "--pitch", "--keys",
                           "s" + ",ArrowDown" * 14 + ",ArrowRight")

        page = result["settings"][0]
        self.assertEqual(page["cursor"], 15, result)
        self.assertEqual(page["masterPitch"], 1, f"one right is a tenth: {result}")

        trace = {key: values for key, values in result["pitch"][0] if key > 0}
        self.assertEqual(len(trace), 1, f"expected one voice: {result['pitch']}")
        self.assertEqual(next(iter(trace.values())), [0, 1],
                         f"the transpose did not reach the sounding note: {result['pitch']}")

    def test_the_hud_lines_read_as_the_transport_it_is(self) -> None:
        """The HUD's own strings, asserted as the lines a reader sees.

        The block is twenty-odd joins and formatters, and every one of them can
        be individually right while the line the reader sees is wrong -- a line
        built in the same scratch variable a formatter writes loses its head,
        which is exactly what happened once here. So the six lines `hudText`
        drew are recorded as it draws them and read back:

            00:02.56/04:13.66 Tick:84/8320 BPM:123
            FPS:30 NPS:12 Polyphony:8
            Notes:151/15497
            POS    bar beat div tick
            MIDI "title" (134 KB)
            -> the lyric

        The block used to be asserted on the pixels instead, by matching glyph
        bitmaps: a console glyph is one 8 x 15 cell, so a cell could be read back
        as a character. The HUD is the page face now (PTE, proportional, drawn
        from sub-pixel runs) and there are no cells to match, so what is
        asserted is the line the player built; the picture is checked by
        `Piano.hudPaints` and by the browser, which is the only place a
        proportional face can actually be looked at.

        HUD = FULL, because SHORT -- the default -- draws the first three lines
        only.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8),
                  dict(note_off(60), tick=400)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        lyrics = [(0, "first line")]
        project = self._project("hud", events, title="A Song", lyrics=lyrics)
        result = self._run(project, 2, 30, "--json",
                           "--var", "Set.hud=2", "--var", "Piano.depth=200")
        hud = result["hud"][0]
        lines = hud["lines"]
        self.assertEqual(len(lines), 6, f"the FULL block is six lines: {lines}")
        self.assertGreater(result["settings"][0]["hudPaints"], 0,
                           "the HUD was never painted")

        # The `^` in a label is the engine's "keep this word in capitals" marker:
        # a Scratch list lookup compares without case, so the face cannot be told
        # to draw a small "s" and the labels have to say it. It is part of the
        # line, and asserting it is asserting that the acronyms stay acronyms.
        self.assertRegex(
            lines[0],
            r"^\d\d:\d\d\.\d\d/\d\d:\d\d\.\d\d Tick:\d+/\d+ \^BPM:\d+$",
            f"line 1 is elapsed/total, tick and tempo: {lines[0]!r}",
        )
        self.assertRegex(lines[1], r"^\^FPS:\d+ \^NPS:\d+ \^Polyphony:\d+$", lines[1])
        self.assertRegex(lines[2], r"^Notes:\d+/\d+$", lines[2])
        self.assertRegex(lines[3], r"^\^POS +\d+ \d+ \d+ +\d+$", lines[3])
        # The title and the size come from the file, not from the notes: the
        # baked song carries both, so they have to survive the bake.
        self.assertEqual(lines[4], '^MIDI "A Song" (1 ^KB)')
        # The lyric line is the one the playhead is inside; one lyric at tick 0
        # covers the whole run. Its words are the file's own, in the file's own
        # case -- the console reader could only ever answer capitals, which is
        # why this line used to be asserted as "First Line".
        self.assertEqual(lines[5], "-> first line")

    def test_a_bar_number_past_ninety_nine_is_three_digits(self) -> None:
        """A bar number is drawn with every digit it has, not with two.

        The ruler and the roll write a bar number with seven-segment numerals,
        and the run used to be split by hand: `floor(n / 10)` for the tens and
        `n % 10` for the ones. Past ninety-nine the tens place is ten, ten is
        not a digit, and `miniDigit` / `flatDigit` answer an unknown numeral
        with their `else` -- which is the mask for a nine. So bar 100 was drawn
        "90", and every bar of a long song was numbered one decade low.

        What is asserted is the run the player hands the segment writer: the
        bar it reached and how many digits it split it into. Two songs whose
        last bar is 99 and 100, seeked to their own end, so the *farthest*
        label is the last bar of the file and the numbers do not depend on how
        fast the machine plays.
        """
        for end, seek, bar, digits in ((6272, 6200, 99, 2), (6336, 6271, 100, 3)):
            events = [dict(note_on(60), tick=0), dict(note_off(60), tick=end)]
            project = self._project(f"bars{bar}", events, ticks=end)
            result = self._run(project, 1.2, 30, "--json",
                               "--var", "Set.hud=0", "--seek", str(seek),
                               "--vars", "piano._mgD,piano._mgG")
            drawn = result["vars"]
            self.assertEqual(drawn["piano._mgD"], bar,
                             f"the song ends on bar {bar}: {drawn}")
            self.assertEqual(drawn["piano._mgG"], digits,
                             f"bar {bar} is {digits} numerals wide: {drawn}")

    def test_the_debug_page_reads_back_off_the_screen(self) -> None:
        """The `D` page stays on the console face, and reads as characters.

        It is the page that exists to be read -- the same numbers as the HUD
        with the mixer beside them -- and it is the one place where the probe
        can still turn the strokes back into text: a console glyph is one
        8 x 15 cell, so replaying the pen into a bitmap and matching a cell
        against the font says what the screen says, not what the variables
        behind it hold.
        """
        events = [dict(note_on(60), tick=0), dict(note_off(60), tick=8),
                  dict(note_off(60), tick=400)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("debug", events, title="A Song")
        # A terminal page starts at column 0 of the 8-pixel grid (x = -240 for a
        # 480-wide stage) and a row is `Term.pitch` (17) tall from 4 px below the
        # top. `Piano.depth=200` keeps the horizon, and with it every note and
        # grid line, below the rows being read.
        result = self._run(project, 2, 30, "--art",
                           "--text", "176,159,142,125,108",
                           "--text-origin", "-240",
                           "--var", "Set.debug=1", "--var", "Piano.depth=200")
        lines = result.get("screen") or []
        self.assertEqual(len(lines), 5, f"the page's first five rows: {lines}")
        self.assertRegex(
            lines[0],
            r"^\d\d:\d\d\.\d\d/\d\d:\d\d\.\d\d +Tick:\d+/\d+ +BPM:\d+ +SK:\d+$",
            f"row 1 is elapsed/total, tick, tempo and the skip count: {lines[0]!r}",
        )
        self.assertRegex(lines[1], r"^FPS:\d+ +NPS:\d+ +P:\d+ +Max:\d+ +Notes:\d+$", lines[1])
        self.assertEqual(lines[2], "Ch Voice  Pitch Pan Exp Vol Mod Prgm")
        # The sixteen channels, one per row, numbered two wide.
        self.assertRegex(lines[3], r"^01 +\d+ +-?\d+ +\d+ +\d+ +\d+ +\d+ +\d+$", lines[3])
        self.assertRegex(lines[4], r"^02 +\d+ +-?\d+ +\d+ +\d+ +\d+ +\d+ +\d+$", lines[4])

    def test_the_lyric_line_follows_the_playhead(self) -> None:
        """The lyric shows the last line whose tick the playhead has reached.

        A lyric is a (tick, words) pair, so "the line the playhead is inside" is
        the last pair at or before the current tick. A cursor that ran ahead
        would sing the next line early; one that lagged would hold the previous
        line past its end. Both are invisible without reading the screen, so the
        block is read at two points of the song and compared with the lyric list
        and the tick the same run reports -- not with a guess at how fast the
        test machine plays.
        """
        events = [dict(note_on(60 + i % 12), tick=i * 16) for i in range(20)]
        events += [dict(note_off(60 + i % 12), tick=i * 16 + 8) for i in range(20)]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        lyrics = [(0, "one"), (48, "two"), (96, "three")]
        project = self._project("lyrics", events, lyrics=lyrics)

        seen = set()
        for seconds in (0.5, 1.5, 3):
            result = self._run(project, seconds, 30, "--json")
            hud = result["hud"][0]
            self.assertEqual(hud["lyricCount"], len(lyrics), hud)
            wanted = [words for tick, words in lyrics if tick <= result["ticks"]]
            self.assertEqual(hud["lyric"], len(wanted),
                             f"at tick {result['ticks']:.0f} the lines so far are {wanted}: {hud}")
            self.assertEqual(hud["lyricText"], wanted[-1] if wanted else "", hud)
            seen.add(hud["lyricText"])
        # The point of the test is that the line *moves*, so at least two of the
        # three runs have to be showing different ones.
        self.assertGreaterEqual(len(seen), 2, f"the lyric never advanced: {seen}")
    def test_a_note_longer_than_its_sample_keeps_sounding(self) -> None:
        """A held note replays its sample instead of going silent half way.

        Scratch cannot loop a sound, and `Sound.playSound` on a target that is
        already playing starts the file again from the first frame
        (`SoundPlayer.play` builds a fresh source node), so a sample is a hard
        ceiling on how long one note can sound. The bank bakes a sustaining
        instrument to `VoiceDur` seconds -- 3 -- and `voice.inc.jsw` replays the
        file when it runs out, which is the only way a 13-second seashore or a
        35-second pad keeps sounding. Without it the note is silent for most of
        its length, and every expression curve that shapes it lands in the
        silence: that is what "the volume does not change" sounds like.

        The count is of `sound_play`, so it says the voice really restarted the
        sound rather than merely staying alive. TEMPO 198 means 52.8 ticks a
        second, so 340 ticks is 6.4 s and 3 s of audio is replayed at least
        twice more.
        """
        sea = SEA                                     # program 122, where the bank put it
        events = [
            dict(kind=2, chan=8, a=122, b=0, voice=0, len=0, track=0, tick=0),
            dict(note_on(67, chan=8), tick=0, len=340, **sea),
            dict(note_off(67, chan=8), tick=340),
            # The clock stops with the last event and a stopped clock stops the
            # voices, so the song has to outlast the note for the note to get its
            # third replay.
            dict(kind=6, chan=-1, a=TEMPO, b=0, voice=0, len=0, track=0, tick=520),
        ]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("held", events)
        result = self._run(project, 7.5, 30, "--plays")
        plays = {voice: count for voice, count in result["plays"][0]}
        self.assertEqual(len(plays), 1, f"one note, one voice: {result['plays']}")
        count = next(iter(plays.values()))
        self.assertGreaterEqual(count, 3,
                                f"6.4 s of note on 3 s of audio has to replay: {count}")

    def test_the_metronome_accents_with_the_higher_click(self) -> None:
        """The two clicks are not interchangeable, and this reads which is which.

        NP4 shipped `MetronomeEffect2` as the accent and `MetronomeEffect1` as
        the plain beat, and the two files were copied here under the wrong names
        the first time -- so the bar sounded *lower* than the beats, which is
        heard as the accents being inverted. Nothing else in the project can tell
        the difference (a test that counts `playSound` calls sees two names), so
        the pitch of the samples themselves is the assertion: the accent is the
        higher of the two, measured as a zero-crossing rate over the loud part of
        the click.
        """
        def click_hz(name: str) -> float:
            with wave.open(str(NP5 / "assets" / f"{name}.wav")) as handle:
                frames, rate, channels = handle.getnframes(), handle.getframerate(), handle.getnchannels()
                raw = handle.readframes(frames)
            samples = struct.unpack("<%dh" % (len(raw) // 2), raw)[::channels]
            peak = max(abs(value) for value in samples) or 1
            loud = [value for value in samples if abs(value) > peak * 0.35]
            crossings = sum(1 for a, b in zip(loud, loud[1:]) if (a < 0) != (b < 0))
            return crossings / 2 / (len(loud) / rate)

        accent = click_hz("metronome-accent")
        beat = click_hz("metronome-beat")
        self.assertGreater(accent, beat,
                           f"the accent must be the higher click: {accent:.0f} Hz vs {beat:.0f} Hz")

    def test_the_metronome_clicks_a_beat_and_accents_the_bar(self) -> None:
        """`M`, or the last row of the page, starts a click on every beat.

        NP4 had this and it is what makes a file practiseable rather than only
        listenable. The click is counted off `Tick.tick`, not off a counter in
        the loop, so it stays on the beat through a tempo change and after a
        seek -- a tick is 1/16 beat here, so a beat is sixteen ticks and the
        accent is `Player.beatsPerBar` beats apart.

        The accent is the higher of NP4's two clicks, and the level sits under
        the song (`Player.metroGain`), because a metronome that is as loud as the
        music is a metronome you turn off.
        """
        events = [
            dict(note_on(60), tick=0, len=8),
            dict(note_off(60), tick=8),
            # The clock stops with its last event, so the song has to last as
            # long as the run or the metronome stops with it.
            dict(kind=6, chan=-1, a=TEMPO, b=0, voice=0, len=0, track=0, tick=520),
        ]
        project = self._project("metronome", events)
        # 4 s of the 198 BPM test tempo is 211 ticks, thirteen beats: three
        # accents (beats 0, 4, 8) and ten plain clicks.
        loud = self._run(project, 4, 60, "--sounds", "--var", "Player.metronome=1")
        counts = dict(loud["sounds"][0])
        self.assertGreater(counts.get("MetronomeBeat", 0), 4,
                           f"a click a beat: {counts}")
        self.assertGreaterEqual(counts.get("MetronomeAccent", 0), 2,
                                f"an accent on the bar: {counts}")
        accent = counts["MetronomeAccent"]
        plain = counts["MetronomeBeat"]
        # Four beats to the bar: three plain clicks per accent, give or take the
        # one the run happens to end in the middle of.
        self.assertLessEqual(abs(plain - accent * 3), accent + 1,
                             f"an accent every fourth beat: {counts}")

        quiet = self._run(project, 2, 60, "--sounds")
        self.assertFalse([name for name in dict(quiet["sounds"][0]) if name.startswith("Metronome")],
                         f"the metronome is off until it is asked for: {quiet['sounds']}")

        keyed = self._run(project, 4, 60, "--sounds", "--keys", "m")
        self.assertIn("MetronomeBeat", dict(keyed["sounds"][0]),
                      f"M must start the metronome: {keyed['sounds']}")

    def test_a_black_midi_walks_its_skips_instead_of_stalling_on_them(self) -> None:
        """A skipped note must cost the clock a compare, not a note of its budget.

        A black MIDI asks for hundreds of notes a tick and may sound a few dozen.
        Every one of the rest used to be *dispatched* -- a dozen list reads to
        reach the clone budget and be refused there -- and every one of them
        incremented `Tick.notes`, the frame's budget of 400. A tick asking for 200
        notes therefore cost a frame of budget for 200 notes that made no sound,
        and a song of 40 such ticks could not finish in the time the music needs:
        the clock fell behind, then jumped ahead to catch up and abandoned the
        rows it jumped over.

        The song here is 40 ticks of 200 notes at 198 BPM -- 0.76 s of music, 8000
        rows -- so a build that keeps time finishes it inside a couple of seconds,
        and one that spends its frame budget on skips needs some thirteen.
        """
        events = []
        for tick in range(40):
            for i in range(200):
                # Twenty ticks long, so the clones pile up and the voice budget
                # refuses most of them: a one-tick note retires before the next
                # one asks, and nothing is ever skipped.
                events.append(dict(note_on(30 + i % 60), tick=tick, len=20))
                events.append(dict(note_off(30 + i % 60), tick=tick + 20))
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("blackwalk", events)
        # `Tick.maxNotes` is the frame's note budget; shrinking it to 20 makes the
        # same failure happen in a small file -- 40 ticks of 200 notes is 12
        # frames a tick when every skip is charged to the budget, and 2 when they
        # are not.
        result = self._run(project, 6, 60, "--var", "Player.black=1", "--var", "Tick.maxNotes=20")
        self.assertEqual(result["stillPlaying"], 0,
                         f"the clock never got through the dense ticks: {result}")
        self.assertGreater(result["skipped"], 1000,
                           f"most of this song has to be skipped to be a test: {result}")

    def test_a_drum_hit_is_quieter_than_a_note_and_fades_instead_of_being_cut(self) -> None:
        """Two things a kit needs that a melodic note does not.

        A kit's samples are mastered for a drum machine playing on its own, and
        against a piano they were the loudest thing in every song; the whole
        percussion side is mixed at `Piano.drumGain` (0.7) to sit under it. The
        level is applied in `voiceMix`, which is the one place that combines
        velocity, the channel faders and the player's knobs, so it survives a
        retune and a program change to a kit needs no second fader.

        A hit also has to *end* quietly. It rings for its sample rather than for
        its note, and a sample is finite: `--trim 2.5` cuts a cymbal's tail mid
        decay, so stopping the voice there was a click at full level. The same
        release ramp a note fades along now covers the last `Piano.releaseTime`
        of the sample.

        Both are read from the volume the voice was given, in two runs of the same
        note -- one on a melodic channel, one on 10, same sample (slot 0) and same
        velocity -- so the only difference is which side of the mix it is on.
        """
        def run(name: str, chan: int, note: int) -> list[float]:
            events = [
                dict(kind=2, chan=0, a=0, b=0, voice=0, len=0, track=0, tick=0),
                dict(note_on(note, chan=chan), tick=0, len=4),
                dict(note_off(note, chan=chan), tick=4),
                dict(kind=6, chan=-1, a=TEMPO, b=0, voice=0, len=0, track=0, tick=520),
            ]
            events.sort(key=lambda e: (e["tick"], e["kind"]))
            result = self._run(self._project(name, events), 4, 60, "--mix")
            volumes = self._mix(result, "volume")
            self.assertEqual(len(volumes), 1, f"one note, one voice: {result['mix']}")
            return next(iter(volumes.values()))

        note = run("drumgain-note", 0, 60)
        drum = run("drumgain-drum", 9, 36)
        # Undo the melodic trim before comparing: the drum is the *same* note,
        # so the only difference left is which side of the mix it is on.
        self.assertAlmostEqual(drum[0] * NOTE_GAIN, note[0] * DRUM_GAIN, delta=0.4,
                               msg=f"the drum is not at drumGain: {drum[0]} vs {note[0]}")
        self.assertGreater(len(drum), 4,
                           f"a cut, not a fade -- the hit ends in one step: {drum}")
        self.assertLess(drum[-1], drum[0] * 0.5,
                        f"the hit never got quieter: {drum}")

    def test_a_held_piano_note_is_not_restruck(self) -> None:
        """A real recording is a one-shot; replaying it would be a re-strike.

        The bank marks a slot retriggerable only when it was looped out of a few
        milliseconds of sample *and* the preset is a sustaining instrument. The
        piano's samples are real recordings trimmed to 2.5 s, so a note held
        twice that long plays once and rings out -- the alternative, replaying
        it, is a second piano note, not a longer one.
        """
        # The bank's own piano, wherever the font put it: sprite index from
        # bank.json, slot and semis from the preset's note 60.
        bank = json.loads(BANK.read_text(encoding="utf-8"))
        preset = bank["presets"][0]
        slot, semis = preset["notes"][60]
        piano = dict(sprite=bank["sprites"].index(preset["sprite"]) if isinstance(bank["sprites"], list) else 0,
                     slot=slot, semis=semis)       # a real recording, not looped out
        events = [
            dict(kind=2, chan=0, a=0, b=0, voice=0, len=0, track=0, tick=0),
            dict(note_on(60), tick=0, len=340, **piano),
            dict(note_off(60), tick=340),
            dict(kind=6, chan=-1, a=TEMPO, b=0, voice=0, len=0, track=0, tick=520),
        ]
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("heldpiano", events)
        result = self._run(project, 7.5, 30, "--plays")
        plays = {voice: count for voice, count in result["plays"][0]}
        self.assertEqual(list(plays.values()), [1],
                         f"the piano must not be restruck: {result['plays']}")

    def test_the_expression_curve_is_heard_for_the_whole_note(self) -> None:
        """CC11 has to reach a note *past* the length of its sample.

        This is the sea: a long note swelling from quiet to loud. The engine
        re-syncs a live player's volume (`SoundBank.setEffects` walks the players
        of the target), so the numbers the voice hands `set volume to` are the
        evidence -- and the last of them has to be well after the 3 s the first
        sample lasts, which is only true because the voice replays it.
        """
        events = [dict(kind=2, chan=8, a=122, b=0, voice=0, len=0, track=0, tick=0)]
        events.append(dict(note_on(67, chan=8), tick=0, len=340, **SEA))
        # CC11 (kind 9) climbing from 24 to 120 across the note, in 16 steps
        for i in range(16):
            events.append(dict(kind=9, chan=8, a=24 + i * 6, b=0, voice=0, len=0,
                               track=0, tick=i * 20))
        events.append(dict(note_off(67, chan=8), tick=340))
        events.append(dict(kind=6, chan=-1, a=TEMPO, b=0, voice=0, len=0, track=0, tick=520))
        events.sort(key=lambda e: (e["tick"], e["kind"]))
        project = self._project("swell", events)

        result = self._run(project, 7.5, 30, "--mix")
        volumes = {name: dict(entries) for name, entries in result["mix"][0]}["volume"]
        values = next(iter(volumes.values()))
        self.assertGreater(len(values), 6, f"the swell must be stepped: {values}")
        self.assertLess(min(values), max(values) * 0.6,
                        f"the note must start well below its loudest: {values}")


if __name__ == "__main__":
    unittest.main()
