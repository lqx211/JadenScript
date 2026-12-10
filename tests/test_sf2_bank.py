"""The SoundFont -> NotePlayer V5 bank step.

The fixture is a hand-built one-preset SoundFont, so the parser, the zone
resolution and the loop bake are all checked against numbers we chose instead
of against a third-party font that is not in the repository.
"""

from __future__ import annotations

import io
import json
import wave
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from array import array
from pathlib import Path

from tools.sf2_bank import Sf2, bake, bank_page, family_of, is_sustaining, kit_program, main, thin_table

RATE = 22050


def _chunk(cid: str, payload: bytes) -> bytes:
    return cid.encode("latin-1") + struct.pack("<I", len(payload)) + payload + (b"\0" if len(payload) & 1 else b"")


def _list(kind: str, payload: bytes) -> bytes:
    return _chunk("LIST", kind.encode("latin-1") + payload)


def _name(text: str) -> bytes:
    return text.encode("latin-1")[:20].ljust(20, b"\0")


class FontBuilder:
    """Just enough of the SF2 format to exercise the reader."""

    def __init__(self):
        self.pcm = array("h")
        self.samples: list[dict] = []
        self.instruments: list[list[list[tuple[int, int]]]] = []
        self.presets: list[tuple[int, int, int]] = []

    def add_sample(self, name: str, frames: int, root: int, loop: tuple[int, int], value: int = 1000) -> int:
        start = len(self.pcm)
        self.pcm.extend(array("h", [value if i % 2 == 0 else -value for i in range(frames)]))
        self.samples.append(
            {"name": name, "start": start, "end": start + frames, "loop": (start + loop[0], start + loop[1]), "root": root}
        )
        return len(self.samples) - 1

    def add_instrument(self, name: str, zones: list[list[tuple[int, int]]]) -> int:
        self.instruments.append((name, zones))
        return len(self.instruments) - 1

    def add_preset(self, name: str, bank: int, program: int, instrument: int) -> int:
        self.presets.append((name, bank, program, instrument))
        return len(self.presets) - 1

    def to_bytes(self) -> bytes:
        phdr = b""
        pbag = b""
        pgen = b""
        gen_index = 0
        for _name_, bank, program, instrument in self.presets:
            phdr += _name(_name_) + struct.pack("<HHHIII", program, bank, len(pbag) // 4, 0, 0, 0)
            pbag += struct.pack("<HH", gen_index, 0)
            pgen += struct.pack("<HH", 41, instrument)
            gen_index += 1
        phdr += _name("EOP") + struct.pack("<HHHIII", 0, 0, len(pbag) // 4, 0, 0, 0)
        pbag += struct.pack("<HH", gen_index, 0)
        pgen += struct.pack("<HH", 0, 0)

        inst = b""
        ibag = b""
        igen = b""
        gen_index = 0
        for _name_, zones in self.instruments:
            inst += _name(_name_) + struct.pack("<H", len(ibag) // 4)
            for gens in zones:
                ibag += struct.pack("<HH", gen_index, 0)
                for oper, amount in gens:
                    igen += struct.pack("<HH", oper, amount & 0xFFFF)
                gen_index += len(gens)
        inst += _name("EOI") + struct.pack("<H", len(ibag) // 4)
        ibag += struct.pack("<HH", gen_index, 0)
        igen += struct.pack("<HH", 0, 0)

        shdr = b""
        for sample in self.samples:
            shdr += (
                _name(sample["name"])
                + struct.pack(
                    "<IIIIIBbHH",
                    sample["start"],
                    sample["end"],
                    sample["loop"][0],
                    sample["loop"][1],
                    RATE,
                    sample["root"],
                    0,
                    0,
                    1,
                )
            )
        shdr += _name("EOS") + struct.pack("<IIIIIBbHH", 0, 0, 0, 0, RATE, 0, 0, 0, 0)

        pdta = (
            _chunk("phdr", phdr)
            + _chunk("pbag", pbag)
            + _chunk("pmod", b"\0" * 10)
            + _chunk("pgen", pgen)
            + _chunk("inst", inst)
            + _chunk("ibag", ibag)
            + _chunk("imod", b"\0" * 10)
            + _chunk("igen", igen)
            + _chunk("shdr", shdr)
        )
        data = array("h", self.pcm)
        if sys.byteorder == "big":
            data.byteswap()
        body = _list("sdta", _chunk("smpl", data.tobytes())) + _list("pdta", pdta)
        return b"RIFF" + struct.pack("<I", len(body) + 4) + b"sfbk" + body


def _write(directory: str, data: bytes, name: str) -> Path:
    path = Path(directory) / name
    path.write_bytes(data)
    return path


def one_preset_font() -> bytes:
    font = FontBuilder()
    soft = font.add_sample("SOFT", 400, 60, (100, 300))
    loud = font.add_sample("LOUD", 200, 72, (50, 150))
    drum = font.add_sample("KICK", 120, 60, (10, 100), value=4000)
    zones = [
        [(43, 0 | (127 << 8)), (44, 0 | (63 << 8)), (54, 1), (53, soft)],
        [(43, 0 | (127 << 8)), (44, 64 | (127 << 8)), (54, 1), (53, loud)],
    ]
    tonal = font.add_instrument("Tonal", zones)
    drum_kit = font.add_instrument("Kit", [[(43, 0 | (127 << 8)), (54, 0), (53, drum)]])
    font.add_preset("Piano-ish", 0, 0, tonal)
    font.add_preset("Strings-ish", 0, 40, tonal)
    font.add_preset("Standard", 128, 0, drum_kit)
    return font.to_bytes()


class RealBankTests(unittest.TestCase):
    """The bank this repository actually ships, if it has been baked.

    Every entry of the note -> sample table has to name a sound that exists on
    the sprite it points at. The voice script plays `"s" + slot`, so a preset
    whose sounds are named after something else is not a wrong sample, it is
    silence: `playSound` with a name nothing matches does nothing and says
    nothing. That is what a piano sprite named `s24, s36, ...` cost once.
    """

    BANK = ROOT_BANK = Path(__file__).resolve().parent.parent / "userspace" / "np5" / "bank"

    def setUp(self) -> None:
        if not (self.BANK / "bank.json").exists():
            self.skipTest("the bank has not been baked (make np5-bank)")

    def test_every_mapped_slot_is_a_sound_the_sprite_has(self) -> None:
        report = json.loads((self.BANK / "bank.json").read_text(encoding="utf-8"))
        sprites = report["sprites"]
        order = sorted(sprites)
        names = {sprite: {sound["name"] for sound in info["sounds"]} for sprite, info in sprites.items()}
        voice = json.loads((self.BANK / "Bank.voice.jsa").read_text(encoding="utf-8"))
        semis = json.loads((self.BANK / "Bank.semis.jsa").read_text(encoding="utf-8"))
        self.assertEqual(len(voice), len(semis))
        checked = 0
        for packed in voice:
            if packed < 0:
                continue                      # "no sample for this note", dropped by the loader
            sprite, slot = divmod(packed, 100000)
            self.assertLess(sprite, len(order), f"packed {packed} names no sprite")
            self.assertIn(f"s{slot}", names[order[sprite]],
                          f"{order[sprite]} has no sound 's{slot}' (it has {sorted(names[order[sprite]])[:6]}...)")
            checked += 1
        self.assertGreater(checked, 20_000, "the table should be mostly playable")


class Sf2BankTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "fixture.sf2"
        self.path.write_bytes(one_preset_font())
        self.sf2 = Sf2(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_presets_and_zones(self):
        self.assertEqual(len(self.sf2.samples), 3)
        self.assertEqual([p.name for p in self.sf2.presets], ["Piano-ish", "Strings-ish", "Standard"])
        self.assertEqual(self.sf2.presets[0].bank, 0)
        self.assertEqual(self.sf2.presets[2].bank, 128)
        self.assertEqual(len(self.sf2.presets[0].zones), 2)

    def test_note_to_sample_and_semitones(self):
        preset = self.sf2.presets[0]
        quiet = self.sf2.lut(preset, 40)
        loud = self.sf2.lut(preset, 100)
        self.assertEqual(quiet[60][0], 0)  # soft layer, root 60
        self.assertEqual(quiet[60][1], 0.0)
        self.assertEqual(loud[60][0], 1)  # loud layer, root 72
        self.assertEqual(loud[60][1], -12.0)
        self.assertEqual(loud[72][1], 0.0)
        self.assertEqual(loud[60][2], 1)  # loop mode reaches the bank

    def test_pitch_correction_moves_the_root_the_other_way(self):
        """A font that stores +48 must not be 96 cents sharp.

        FluidSynth is the reference here: rendering these presets and measuring
        the result put the error at exactly twice the correction when the
        correction is *added* to the key number, so it is subtracted.
        """
        font = FontBuilder()
        flat = font.add_sample("FLAT", 400, 70, (100, 300))
        flat_sample = font.samples[flat]
        instrument = font.add_instrument("One", [[(43, 0 | (127 << 8)), (54, 1), (53, flat)]])
        font.add_preset("Tuned", 0, 0, instrument)
        data = font.to_bytes()
        # Rewrite the correction byte of the first sample: +48 cents.
        marker = _name("FLAT")
        at = data.index(marker)
        data = bytearray(data)
        data[at + 41] = 48
        del flat_sample

        saved = Path(self.tmp.name) / "tuned.sf2"
        saved.write_bytes(bytes(data))
        sf2 = Sf2(saved)
        self.assertEqual(sf2.samples[0].pitch_correction, 48)
        zone = sf2.presets[0].zones[0]
        # Root key 70 sounds 0.48 semitones BELOW key 70, so playing key 70 is
        # +0.48 semitones up from the sample.
        self.assertAlmostEqual(sf2.semitones(zone, 70), 0.48, places=3)
        self.assertAlmostEqual(sf2.semitones(zone, 60), -9.52, places=3)

    def test_drum_zone_is_a_one_shot(self):
        drums = self.sf2.lut(self.sf2.presets[2], 100)
        self.assertEqual(drums[38][0], 2)
        self.assertEqual(drums[38][2], 0)

    def test_programs_keeps_only_the_instruments_an_edition_asked_for(self):
        """A 489 MB font cannot be carried whole, so `--programs` is the choice.

        `--programs` is the melodic list; the drum kit is chosen by `--kits`,
        because the same program number means a different thing in bank 128 --
        a list carrying the melodic 24, 25, 32 and 40 would otherwise bake four
        kits nobody asked for, and a kit is sixty samples.
        """
        saved = Path(self.tmp.name) / "all.sf2"
        saved.write_bytes(one_preset_font())
        picked = Path(self.tmp.name) / "picked"
        with redirect_stdout(io.StringIO()):
            main(["build", str(saved), "-o", str(picked), "--programs", "0"])
        report = json.loads((picked / "bank.json").read_text(encoding="utf-8"))
        self.assertEqual([(p["bank"], p["program"]) for p in report["presets"]],
                         [(0, 0), (128, 0)])

        one = Path(self.tmp.name) / "one"
        with redirect_stdout(io.StringIO()):
            main(["build", str(saved), "-o", str(one), "--programs", "40"])
        report = json.loads((one / "bank.json").read_text(encoding="utf-8"))
        # The standard kit comes along: a General MIDI file's channel 10 is
        # bank 128 program 0 whatever the melodic list says.
        self.assertEqual([(p["bank"], p["program"]) for p in report["presets"]],
                         [(0, 40), (128, 0)])

        no_kits = Path(self.tmp.name) / "nokits"
        with redirect_stdout(io.StringIO()):
            main(["build", str(saved), "-o", str(no_kits), "--programs", "40",
                  "--kits", ""])
        report = json.loads((no_kits / "bank.json").read_text(encoding="utf-8"))
        self.assertEqual([(p["bank"], p["program"]) for p in report["presets"]], [(0, 40)])

    def test_keys_keeps_a_few_samples_per_instrument_and_stretches_between(self):
        """A font that records one sample per key cannot be carried whole.

        `--keys` takes every n-th sample and plays the notes between from the
        nearest one, corrected by the distance -- what a sampler does with one
        sample across four keys. The correction is what makes it right: the slot
        is the kept sample, the semitones are `note - its root`.
        """
        font = FontBuilder()
        samples = []
        for i, root in enumerate((60, 64, 68, 72)):
            sample = font.add_sample(f"S{i}", 400, root, (100, 300))
            samples.append(sample)
        zones = [[(43, root | (root << 8)), (54, 1), (53, samples[i])]
                 for i, root in enumerate((60, 64, 68, 72))]
        font.add_instrument("Four", zones)
        font.add_preset("Four", 0, 0, 0)
        sf2 = Sf2(_write(self.tmp.name, font.to_bytes(), "four.sf2"))
        table = sf2.lut(sf2.presets[0], 100)
        self.assertEqual({sample for sample, _, _, _ in table if sample >= 0}, set(samples))

        thinned = thin_table(table, 2)
        kept = {sample for sample, _, _, _ in thinned if sample >= 0}
        self.assertEqual(len(kept), 2, thinned)
        self.assertEqual(kept, {samples[0], samples[3]}, "the ends are kept")
        for note, (sample, semis, _loop, _att) in enumerate(thinned):
            if sample < 0:
                continue
            root = 60 if sample == samples[0] else 72
            self.assertAlmostEqual(note - semis, root, places=3,
                                   msg=f"note {note} on sample {sample}")

    def test_a_zone_level_is_ignored_unless_asked_for(self):
        """The fonts here are level-matched sample by sample, so their zone
        attenuation is not a mix -- `MS_Basic`'s piano says -14 dB and its fast
        strings -42 dB. The bake uses the samples as recorded and `--attenuation`
        is the opt-in for a font that really means it."""
        font = FontBuilder()
        plain = font.add_sample("PLAIN", 400, 60, (100, 300), value=8000)
        quiet = font.add_sample("QUIET", 400, 60, (100, 300), value=8000)
        font.add_instrument("Plain", [[(43, 0 | (127 << 8)), (54, 1), (53, plain)]])
        font.add_instrument("Quiet", [[(43, 0 | (127 << 8)), (54, 1), (53, quiet), (48, 60)]])
        font.add_preset("Loud", 0, 0, 0)
        font.add_preset("Soft", 0, 1, 1)
        saved = Path(self.tmp.name) / "levels.sf2"
        saved.write_bytes(font.to_bytes())

        def peak_of(directory: Path, program: int) -> int:
            report = json.loads((directory / "bank.json").read_text(encoding="utf-8"))
            preset = next(p for p in report["presets"] if p["program"] == program)
            slot = preset["notes"][60][0]
            path = directory / "sounds" / preset["sprite"] / f"s{slot}.wav"
            with wave.open(str(path)) as handle:
                pcm = array("h", handle.readframes(handle.getnframes()))
            return max(abs(v) for v in pcm)

        as_recorded = Path(self.tmp.name) / "recorded"
        with redirect_stdout(io.StringIO()):
            main(["build", str(saved), "-o", str(as_recorded)])
        self.assertEqual(peak_of(as_recorded, 0), peak_of(as_recorded, 1))

        honoured = Path(self.tmp.name) / "honoured"
        with redirect_stdout(io.StringIO()):
            main(["build", str(saved), "-o", str(honoured), "--attenuation"])
        self.assertAlmostEqual(peak_of(honoured, 1) / peak_of(honoured, 0), 0.5, places=2)

    def test_bake_repeats_the_loop_to_the_target_length(self):
        sample = self.sf2.samples[0]
        pcm, extended = bake(self.sf2, sample, 1, 0.5)
        self.assertTrue(extended)
        self.assertEqual(len(pcm), int(0.5 * sample.rate))
        # Everything between the fades is the 200-frame loop, repeated.
        loop = pcm_of(self.sf2, sample)[100:300]
        self.assertEqual(pcm[200 : 200 + len(loop)], loop)

    def test_one_shot_keeps_its_length(self):
        sample = self.sf2.samples[2]
        pcm, extended = bake(self.sf2, sample, 0, 2.0)
        self.assertFalse(extended)
        self.assertEqual(len(pcm), sample.frames)

    def test_an_ambience_sample_gets_a_soft_onset_and_headroom(self):
        """Seashore, helicopter and applause arrive at full level instantly.

        Measured on ``gm.sf2``: the seashore is at its steady loudness 10 ms in,
        where a flute takes 60 ms and a string section 30 -- there is no attack
        to preserve, just a step from silence to a wall of noise. So those three
        programs are the one family baked with a long fade-in and a level trim;
        a note keeps its own attack, because rounding off a piano's is worse
        than the problem.
        """
        from tools.sf2_bank import Preset, shape_of

        sea = Preset(0, "Seashore", 0, 122)
        piano = Preset(1, "Piano", 0, 0)
        gunshot = Preset(2, "Gunshot", 0, 127)
        self.assertEqual(shape_of(sea, 0.4, 0.7), (0.4, 0.7))
        self.assertEqual(shape_of(piano, 0.4, 0.7), (0.002, 1.0))
        # a percussive effect is a transient -- it keeps its attack
        self.assertEqual(shape_of(gunshot, 0.4, 0.7), (0.002, 1.0))

    def test_the_fade_and_the_gain_reach_the_baked_pcm(self):
        sample = self.sf2.samples[0]
        plain, _ = bake(self.sf2, sample, 1, 0.5)
        soft, _ = bake(self.sf2, sample, 1, 0.5, fade_in=0.1, gain=0.5)
        self.assertEqual(len(plain), len(soft))
        # Ramped up from silence: the first 10 ms is much quieter than it was.
        head = int(0.01 * sample.rate)
        self.assertLess(max(abs(x) for x in soft[:head]), max(abs(x) for x in plain[:head]) / 2)
        # And the level through the middle is the trim, not the sample.
        mid = slice(len(plain) // 2, len(plain) // 2 + 200)
        self.assertAlmostEqual(max(abs(x) for x in soft[mid]) / max(abs(x) for x in plain[mid]),
                               0.5, delta=0.05)

    def test_families(self):
        # Program 0 is its own family: a real piano is a sample per key, so it
        # cannot share a sprite with the chromatic percussion (see FAMILIES).
        self.assertEqual(family_of(self.sf2.presets[0]), "gm.p")
        self.assertEqual(family_of(self.sf2.presets[1]), "gm.c")
        self.assertEqual(family_of(self.sf2.presets[2]), "gm.h")
        self.assertTrue(is_sustaining(self.sf2.presets[1]))
        self.assertFalse(is_sustaining(self.sf2.presets[0]))

    def test_build_writes_a_playable_bank(self):
        out = Path(self.tmp.name) / "bank"
        with redirect_stdout(io.StringIO()):
            code = main(["build", str(self.path), "-o", str(out), "--banks", "0,128", "--sustain", "0.4", "--decay", "0.2"])
        self.assertEqual(code, 0)
        report = json.loads((out / "bank.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["presets"]), 3)
        self.assertEqual(set(report["sprites"]), {"synth.gm.p", "synth.gm.c", "synth.gm.h"})
        self.assertTrue((out / "synth.gm.jsw").exists())
        for sprite, info in report["sprites"].items():
            self.assertLessEqual(info["count"], 100)
            for sound in info["sounds"]:
                self.assertTrue((out / sound["file"]).exists(), f"{sprite}/{sound['name']} missing")
        # The sustained preset is baked to the requested length, the drum is not.
        strings = next(p for p in report["presets"] if p["name"] == "Strings-ish")
        slot = strings["notes"][60][0]
        wav = next(s for s in report["sprites"][strings["sprite"]]["sounds"] if s["name"] == f"s{slot}")
        self.assertEqual(wav["frames"], int(0.4 * RATE))
        drums = next(p for p in report["presets"] if p["bank"] == 128)
        kick = next(s for s in report["sprites"][drums["sprite"]]["sounds"])
        self.assertEqual(kick["frames"], 120)

    def test_a_midi_bank_number_is_not_a_sound_font_bank_number(self):
        """MIDI bank 1 is a variation; sound font bank 128 is the drums.

        They collide: 1 * 128 is 128, so a file that asks for MIDI bank 1 in a
        font that has drums would otherwise play a drum kit on a melodic
        channel. XG spells the kits 126 and 127 rather than GM2's 120, so
        everything from 120 up is percussion.
        """
        banks = [0, 128]
        self.assertEqual(bank_page(banks, 1, 0), 0, "MIDI bank 1 is not the drum bank")
        self.assertEqual(bank_page(banks, 0, 0), 0)
        self.assertEqual(bank_page(banks, 120, 3), 128)
        self.assertEqual(bank_page(banks, 127, 0), 128, "XG names the drum kits 127")
        self.assertEqual(bank_page(banks, 126, 0), 128)
        self.assertEqual(bank_page([0], 120, 0), 0, "a font with no drums has to answer something")

    def test_gm2_kit_numbers_find_their_program(self):
        """GM2 numbers its kits 0, 1, 3, 8; the font keeps them 8 or 16 apart.

        Handing the kit number straight to the bank is what played the standard
        drums for a file that asked for the electronic kit, and kit 4 or 8 are
        not even a multiple of 8 -- they are 25 and 56 in a GM font.
        """
        programs = {0, 8, 16, 24, 25, 32, 40, 48, 56}
        self.assertEqual(kit_program(programs, 0), 0)
        self.assertEqual(kit_program(programs, 1), 8)
        self.assertEqual(kit_program(programs, 3), 24)
        self.assertEqual(kit_program(programs, 4), 25)
        self.assertEqual(kit_program(programs, 8), 56)
        self.assertEqual(kit_program(programs, 24), 24, "a file that sends the program itself")
        self.assertEqual(kit_program({0, 8}, 3), 8, "the nearest kit a thin bank carries")

    def test_the_runtime_map_names_every_bank_and_its_kit_table(self):
        """A loader finds a bank by its (CC0, CC32) pair and a kit by its number."""
        out = Path(self.tmp.name) / "bank"
        with redirect_stdout(io.StringIO()):
            main(["build", str(self.path), "-o", str(out), "--sustain", "0.2", "--decay", "0.1"])

        def read(name):
            return json.loads((out / name).read_text(encoding="utf-8"))

        # Melodic first, the drum bank last, and the drum bank answers to GM2's
        # 120 rather than to the `1` its bank number would split into.
        self.assertEqual(read("Bank.pageMsb.jsa"), [0, 120])
        self.assertEqual(read("Bank.pageLsb.jsa"), [0, 0])
        kits = read("Bank.kitMap.jsa")
        self.assertEqual(len(kits), 2 * 128)
        self.assertEqual(kits[128], 0)
        self.assertEqual(kits[128 + 3], 0, "this fixture has one kit; every kit lands on it")
        self.assertEqual(kits[3], 3, "the melodic page has no kits: a number is a program")
        self.assertIn("public Song.bankBanks = 2;", (out / "map.jsw").read_text(encoding="utf-8"))

    def test_the_drum_kits_can_come_from_another_font(self):
        """`--drums-from`: the kits are read from that font, the rest from this one.

        A kit whose samples are a performance sliced one key at a time cannot be
        checked -- nothing in the zone table says which drum a slice is -- so the
        drum bank has to be able to come from a font whose samples are *named*.
        """
        melodic = FontBuilder()
        piano = melodic.add_sample("PIANO", 400, 60, (100, 300))
        tonal = melodic.add_instrument("Tonal", [[(43, 0 | (127 << 8)), (54, 1), (53, piano)]])
        melodic.add_preset("Main Piano", 0, 0, tonal)

        drums = FontBuilder()
        kick = drums.add_sample("NAMED KICK", 200, 36, (10, 100), value=3000)
        kit = drums.add_instrument("Named Kit", [[(43, 0 | (127 << 8)), (54, 0), (53, kick)]])
        drums.add_preset("Drum Font Kit", 128, 0, kit)

        main_path = _write(self.tmp.name, melodic.to_bytes(), "main.sf2")
        drum_path = _write(self.tmp.name, drums.to_bytes(), "drums.sf2")
        out = Path(self.tmp.name) / "mixed"
        with redirect_stdout(io.StringIO()):
            code = main(["build", str(main_path), "-o", str(out), "--sustain", "0.2",
                         "--decay", "0.1", "--drums-from", str(drum_path)])
        self.assertEqual(code, 0)
        report = json.loads((out / "bank.json").read_text(encoding="utf-8"))
        names = {preset["name"] for preset in report["presets"]}
        self.assertIn("Main Piano", names)
        self.assertIn("Drum Font Kit", names, "the kit did not come from the drum font")
        self.assertNotIn("Standard", names)
        kit_preset = next(p for p in report["presets"] if p["bank"] == 128)
        slot = kit_preset["notes"][36][0]
        source = next(s["source"] for s in report["sprites"][kit_preset["sprite"]]["sounds"]
                      if s["name"] == f"s{slot}")
        self.assertEqual(source, "NAMED KICK")

    def test_generated_source_compiles(self):
        out = Path(self.tmp.name) / "bank"
        with redirect_stdout(io.StringIO()):
            main(["build", str(self.path), "-o", str(out), "--sustain", "0.2", "--decay", "0.1"])
        from tests.helpers import compile_source

        _, project = compile_source((out / "synth.gm.jsw").read_text(encoding="utf-8"))
        sprites = {t.name for t in project.targets}
        self.assertIn("synth.gm.p", sprites, "the piano's own sprite")
        self.assertIn("synth.gm.h", sprites, "the drum kits' sprite")


class OneShotTests(unittest.TestCase):
    """A percussion sample is cut to one hit.

    LX5's kits are slices of a kit *loop*: the sample behind a key holds its
    drum, goes silent, and plays the next hit 1.3 s later. Played for one hit
    that is heard as a second, wrong drum -- the bug this cut exists for.
    """

    RATE = 48000

    def two_hits(self) -> array:
        pcm = array("h", [0] * int(self.RATE * 1.6))
        for i in range(int(self.RATE * 0.05)):
            pcm[i] = 20000 if i % 2 else -20000
        for i in range(int(self.RATE * 0.05), int(self.RATE * 0.3)):
            pcm[i] = int(20000 * (1 - (i - self.RATE * 0.05) / (self.RATE * 0.25)))
        for i in range(int(self.RATE * 1.25), int(self.RATE * 1.30)):
            pcm[i] = 18000 if i % 2 else -18000
        return pcm

    def test_a_second_hit_is_cut_off(self):
        from tools.sf2_bank import one_shot

        out = one_shot(self.two_hits(), self.RATE)
        self.assertLess(len(out), int(self.RATE * 0.4),
                        f"the hit ends at 0.3 s, got {len(out) / self.RATE:.2f} s")
        self.assertGreater(len(out), int(self.RATE * 0.25), "the hit itself has to survive")

    def test_a_sample_that_never_goes_quiet_is_left_alone(self):
        from tools.sf2_bank import one_shot

        steady = array("h", [int(1500 * ((i % 40) - 20)) for i in range(int(self.RATE * 1.0))])
        steady[0] = 20000
        self.assertEqual(len(one_shot(steady, self.RATE)), len(steady),
                         "a tone with no gap is one sound, not two")

    def test_a_crash_that_decays_to_the_end_is_left_alone(self):
        from tools.sf2_bank import one_shot

        crash = array("h", [int(9000 * (1 - i / (self.RATE * 2))) * (1 if i % 2 else -1)
                            for i in range(int(self.RATE * 2))])
        self.assertEqual(len(one_shot(crash, self.RATE)), len(crash))


def pcm_of(sf2: Sf2, sample) -> array:
    """The reader's own, which seeks: the font is never held whole."""
    from tools.sf2_bank import pcm_of as reader_pcm

    return reader_pcm(sf2, sample)


if __name__ == "__main__":
    unittest.main()
