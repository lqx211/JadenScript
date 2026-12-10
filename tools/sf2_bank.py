#!/usr/bin/env python3
"""Turn a SoundFont into a NotePlayer V5 sample bank.

Usage::

    python3 tools/sf2_bank.py inspect ~/Documents/MuseScore3/SoundFonts/gm.sf2
    python3 tools/sf2_bank.py build   ~/Documents/MuseScore3/SoundFonts/gm.sf2

``inspect`` prints what the file actually contains: presets, zones, sample and
loop lengths, and the size a baking policy would produce. ``build`` writes the
bank a NotePlayer V5 project imports.

Why a bake step at all: Scratch sounds have pitch/pan/volume effects and
nothing else -- there are no loop points. The SoundFonts here are tiny-loop
fonts (``gm.sf2``: samples are 91 ms long on average, loops 4 ms), so playing
one as-is gives a click, not a note. A looped sample is therefore rendered as
``attack + loop repeated to N seconds + fade``, which is what a hardware
sampler does with the same data; one-shots keep their natural length.

The file is still finite, and a MIDI is not: in a real one a few percent of the
notes outlast any fixed bake (a 13 s seashore, a 35 s string pad, a 6 s sung
note), and those are the notes a listener notices. So the voice gets
``VoiceDur`` -- how long each slot's audio lasts -- and replays the file when it
runs out, which `Sound.playSound` does by restarting it on the same target.
That is why ``--sustain`` is worth more than a second or two: every replay is a
re-attack (the beginning of the file), so the bake length is how often the
instrument is re-articulated inside one held note.

The table this writes is what the compiler bakes into the event stream, so the
runtime never searches for a zone::

    preset, note -> (sprite, sound slot, semitones)

``semitones`` is Scratch's pitch effect unit, so a voice clone only needs
``Sound.setEffect("PITCH", semitones + bend)``.
"""

from __future__ import annotations

import argparse
import gc
import json
import shutil
import struct
import sys
import wave
from array import array
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- SF2 parsing

GEN_PAN = 17
GEN_INSTRUMENT = 41
GEN_KEY_RANGE = 43
GEN_VEL_RANGE = 44
GEN_ATTENUATION = 48
GEN_COARSE_TUNE = 51
GEN_FINE_TUNE = 52
GEN_SAMPLE_ID = 53
GEN_SAMPLE_MODES = 54
GEN_SCALE_TUNING = 56
GEN_OVERRIDING_ROOT_KEY = 58

_SIGNED_GENS = {GEN_PAN, GEN_COARSE_TUNE, GEN_FINE_TUNE}


def _chunks(buf: bytes, off: int, end: int):
    while off + 8 <= end:
        cid = buf[off : off + 4].decode("latin-1")
        size = struct.unpack_from("<I", buf, off + 4)[0]
        yield cid, off + 8, size
        off += 8 + size + (size & 1)


def _find_list(buf: bytes, off: int, end: int, name: str):
    for cid, body, size in _chunks(buf, off, end):
        if cid != "LIST":
            continue
        if buf[body : body + 4].decode("latin-1") == name:
            return body + 4, body + size
        found = _find_list(buf, body + 4, body + size, name)
        if found:
            return found
    return None


def _cstr(buf: bytes, off: int, length: int) -> str:
    return buf[off : off + length].split(b"\0")[0].decode("latin-1", "replace").strip()


@dataclass
class Sample:
    index: int
    name: str
    start: int
    end: int
    loop_start: int
    loop_end: int
    rate: int
    original_pitch: int
    pitch_correction: int
    sample_type: int

    @property
    def frames(self) -> int:
        return max(0, self.end - self.start)

    @property
    def seconds(self) -> float:
        return self.frames / self.rate if self.rate else 0.0

    @property
    def has_loop(self) -> bool:
        return 0 < self.loop_start < self.loop_end <= self.end


@dataclass
class Zone:
    key_lo: int = 0
    key_hi: int = 127
    vel_lo: int = 0
    vel_hi: int = 127
    sample: int = -1
    coarse: int = 0
    fine: int = 0
    scale: int = 100
    root_override: int | None = None
    attenuation: float = 0.0
    pan: float = 0.0
    loop_mode: int = 0

    def under(self, outer: "Zone") -> "Zone":
        """``outer`` (preset level) on top of ``self`` (instrument level)."""
        return Zone(
            key_lo=max(self.key_lo, outer.key_lo),
            key_hi=min(self.key_hi, outer.key_hi),
            vel_lo=max(self.vel_lo, outer.vel_lo),
            vel_hi=min(self.vel_hi, outer.vel_hi),
            sample=self.sample,
            coarse=outer.coarse or self.coarse,
            fine=outer.fine or self.fine,
            scale=outer.scale if outer.scale != 100 else self.scale,
            root_override=outer.root_override if outer.root_override is not None else self.root_override,
            attenuation=outer.attenuation or self.attenuation,
            pan=outer.pan or self.pan,
            loop_mode=outer.loop_mode or self.loop_mode,
        )


@dataclass
class Preset:
    index: int
    name: str
    bank: int
    program: int
    zones: list[Zone] = field(default_factory=list)


class Sf2:
    """A SoundFont read *without* loading its samples.

    The font this player is baked from is 2.9 GB and grows; reading it whole put
    three gigabytes into a Python process that then also held its own copies,
    which is what swapped a 16 GB machine to death. Nothing here needs the
    samples until one is baked, so only the `pdta` index is read -- a few MB --
    and `pcm_of` seeks to one sample's frames on demand. `smpl` is recorded as a
    file offset, never as bytes.
    """

    def __init__(self, path: Path):
        self.path = path
        size = path.stat().st_size
        with path.open("rb") as handle:
            if handle.read(4) not in (b"RIFF", b"RIFX"):
                raise ValueError(f"{path}: not a RIFF file")
            self._pdta_offset, self._pdta_size = self._find_chunk(handle, size, "pdta")
            self.smpl_offset, self.smpl_size = self._find_chunk(handle, size, "smpl")
            if self._pdta_size > 0:
                handle.seek(self._pdta_offset)
                self.pdta = handle.read(self._pdta_size)
            else:
                self.pdta = b""
        if self._pdta_size <= 0:
            raise ValueError(f"{path}: no pdta chunk (not a SoundFont)")
        if self.smpl_size <= 0:
            raise ValueError(f"{path}: no smpl chunk (compressed or empty font)")
        self._sub = {cid: (body, size) for cid, body, size in _chunks(self.pdta, 0, len(self.pdta))}
        self.samples = self._read_samples()
        self.presets = self._read_presets()

    @staticmethod
    def _find_chunk(handle, end: int, name: str) -> tuple[int, int]:
        """File offset and size of the `name` chunk, found by seeking past every
        chunk in front of it: `smpl` sits two gigabytes in and must not be read
        to be found."""
        def walk(off: int, stop: int):
            while off + 8 <= stop:
                handle.seek(off)
                header = handle.read(8)
                if len(header) < 8:
                    return None
                cid = header[:4].decode("latin-1")
                size = struct.unpack_from("<I", header, 4)[0]
                body = off + 8
                if cid == "LIST" and size >= 4:
                    handle.seek(body)
                    kind = handle.read(4).decode("latin-1")
                    if kind == name:
                        return body + 4, size - 4
                    inner = walk(body + 4, body + size)
                    if inner:
                        return inner
                elif cid == name:
                    return body, size
                off = body + size + (size & 1)
            return None

        found = walk(12, end)          # past "RIFF" <size> "sfbk"
        return found if found else (-1, -1)

    def _count(self, cid: str, stride: int) -> int:
        return self._sub[cid][1] // stride

    def _gens(self, table: str, first: int, count: int) -> dict[int, int]:
        body, _ = self._sub[table]
        gens: dict[int, int] = {}
        for i in range(first, first + count):
            oper, amount = struct.unpack_from("<HH", self.pdta, body + i * 4)
            if oper in _SIGNED_GENS:
                amount = struct.unpack("<h", struct.pack("<H", amount))[0]
            gens[oper] = amount
        return gens

    def _read_samples(self) -> list[Sample]:
        body, size = self._sub["shdr"]
        out = []
        for i in range(max(0, size // 46 - 1)):
            off = body + i * 46
            start, end, ls, le, rate = struct.unpack_from("<IIIII", self.pdta, off + 20)
            out.append(
                Sample(
                    index=i,
                    name=_cstr(self.pdta, off, 20),
                    start=start,
                    end=end,
                    loop_start=ls,
                    loop_end=le,
                    rate=rate or 44100,
                    original_pitch=self.pdta[off + 40],
                    pitch_correction=struct.unpack_from("<b", self.pdta, off + 41)[0],
                    sample_type=struct.unpack_from("<H", self.pdta, off + 44)[0],
                )
            )
        return out

    def _read_presets(self) -> list[Preset]:
        phdr, phdr_size = self._sub["phdr"]
        ninst = self._count("inst", 22) - 1
        npresets = phdr_size // 38 - 1
        presets = []
        for i in range(max(0, npresets)):
            off = phdr + i * 38
            first = struct.unpack_from("<H", self.pdta, off + 24)[0]
            last = struct.unpack_from("<H", self.pdta, off + 62)[0] if i + 1 < npresets else self._count("pbag", 4)
            preset = Preset(
                index=i,
                name=_cstr(self.pdta, off, 20),
                bank=struct.unpack_from("<H", self.pdta, off + 22)[0],
                program=struct.unpack_from("<H", self.pdta, off + 20)[0],
            )
            preset.zones = self._preset_zones(first, last, ninst)
            presets.append(preset)
        return presets

    def _bag_gens(self, table: str, gen_table: str, bag: int) -> dict[int, int]:
        body, _ = self._sub[table]
        gen_index = struct.unpack_from("<H", self.pdta, body + bag * 4)[0]
        # The last bag of a preset/instrument still ends where the *next* bag in
        # the global table starts, so the range cannot stop at ``last``.
        if bag + 1 < self._count(table, 4):
            next_gen = struct.unpack_from("<H", self.pdta, body + (bag + 1) * 4)[0]
        else:
            next_gen = self._count(gen_table, 4)
        return self._gens(gen_table, gen_index, next_gen - gen_index)

    def _preset_zones(self, first: int, last: int, ninst: int) -> list[Zone]:
        inst, _ = self._sub["inst"]
        zones: list[Zone] = []
        outer = Zone()
        for bag in range(first, last):
            gens = self._bag_gens("pbag", "pgen", bag)
            if GEN_INSTRUMENT not in gens:
                outer = _zone_from_gens(gens, outer)
                continue
            inst_index = gens[GEN_INSTRUMENT]
            if not 0 <= inst_index < ninst:
                continue
            zones.extend(self._instrument_zones(inst_index, inst, _zone_from_gens(gens, Zone())))
        return zones

    def _instrument_zones(self, inst_index: int, inst: int, outer: Zone) -> list[Zone]:
        first = struct.unpack_from("<H", self.pdta, inst + inst_index * 22 + 20)[0]
        last = struct.unpack_from("<H", self.pdta, inst + (inst_index + 1) * 22 + 20)[0]
        global_zone = Zone()
        out = []
        for bag in range(first, last):
            gens = self._bag_gens("ibag", "igen", bag)
            if GEN_SAMPLE_ID not in gens:
                global_zone = _zone_from_gens(gens, global_zone)
                continue
            zone = _zone_from_gens(gens, global_zone)
            zone.sample = gens[GEN_SAMPLE_ID]
            out.append(zone.under(outer))
        return out

    def semitones(self, zone: Zone, note: int) -> float:
        """How far ``note`` is from the pitch this sample sounds at, in semitones.

        ``chPitchCorrection`` is *subtracted* from the key number. That sign is
        not guesswork: rendering the same program and note with FluidSynth and
        measuring both puts the error at exactly ``2 * correction`` cents when it
        is added, so a font that stores 48 adds up to a semitone of error --
        Voice Oohs, Bassoon and Ocarina were all audibly out of tune.
        """
        sample = self.samples[zone.sample]
        root = zone.root_override if zone.root_override is not None else sample.original_pitch
        if not 0 <= root <= 127:
            root = 60
        root_pitch = root - sample.pitch_correction / 100.0
        semis = (note - root_pitch) * zone.scale / 100.0 + zone.coarse + zone.fine / 100.0
        return round(semis, 3)

    def lut(self, preset: Preset, velocity: int) -> list[tuple[int, float, int, float]]:
        """128 entries of (sample, semitones, loop mode, attenuation dB).

        Sample -1 is silence. The fourth field is the zone's own attenuation,
        which `build` only applies when asked (`--attenuation`): the fonts here
        are already level-matched sample by sample, and their zone levels say
        otherwise. A zone past `MUTED_DB` writes the maximum generator value --
        "no level here" -- and is only used when nothing else covers the note.
        """
        out: list[tuple[int, float, int, float]] = []
        for note in range(128):
            match = None
            muted = None
            for zone in preset.zones:
                if not zone.key_lo <= note <= zone.key_hi:
                    continue
                if not zone.vel_lo <= velocity <= zone.vel_hi:
                    continue
                if zone.attenuation > MUTED_DB:
                    if muted is None:
                        muted = zone
                    continue
                if match is None or (zone.vel_lo, -(zone.key_hi - zone.key_lo)) > (match.vel_lo, -(match.key_hi - match.key_lo)):
                    match = zone
            if match is None:
                match = muted
            if match is None:
                out.append((-1, 0.0, 0, 0.0))
            else:
                out.append((match.sample, self.semitones(match, note), match.loop_mode,
                            match.attenuation))
        return out

    @staticmethod
    def gain_of(attenuation: float) -> float:
        """SF2 attenuation (dB) -> linear gain, with `MUTED_DB` as "unknown"."""
        if attenuation > MUTED_DB:
            return 1.0
        return 10.0 ** (-max(0.0, attenuation) / 20.0)


def _zone_from_gens(gens: dict[int, int], base: Zone) -> Zone:
    zone = Zone(**base.__dict__)
    if GEN_KEY_RANGE in gens:
        zone.key_lo, zone.key_hi = gens[GEN_KEY_RANGE] & 0xFF, (gens[GEN_KEY_RANGE] >> 8) & 0xFF
    if GEN_VEL_RANGE in gens:
        zone.vel_lo, zone.vel_hi = gens[GEN_VEL_RANGE] & 0xFF, (gens[GEN_VEL_RANGE] >> 8) & 0xFF
    if GEN_COARSE_TUNE in gens:
        zone.coarse = gens[GEN_COARSE_TUNE]
    if GEN_FINE_TUNE in gens:
        zone.fine = gens[GEN_FINE_TUNE]
    if GEN_SCALE_TUNING in gens:
        zone.scale = gens[GEN_SCALE_TUNING]
    if GEN_OVERRIDING_ROOT_KEY in gens:
        zone.root_override = gens[GEN_OVERRIDING_ROOT_KEY] & 0x7F
    if GEN_ATTENUATION in gens:
        zone.attenuation = gens[GEN_ATTENUATION] / 10.0
    if GEN_PAN in gens:
        zone.pan = gens[GEN_PAN] / 10.0
    if GEN_SAMPLE_MODES in gens:
        zone.loop_mode = gens[GEN_SAMPLE_MODES]
    return zone


# ------------------------------------------------------------------- baking


def pcm_of(sf2: Sf2, sample: Sample) -> array:
    """One sample's frames, seeked out of the file -- the font is never in memory."""
    frames = max(0, sample.end - sample.start)
    out = array("h")
    if not frames:
        return out
    with sf2.path.open("rb") as handle:
        handle.seek(sf2.smpl_offset + sample.start * 2)
        out.frombytes(handle.read(frames * 2))
    if sys.byteorder == "big":
        out.byteswap()
    return out


#: The GM programs that are a *continuous texture* rather than a note: seashore,
#: helicopter, applause. They are the ones the sound font gives a long looped
#: noise sample with no transient -- and, measured on ``gm.sf2``, the ones that
#: arrive at full level in the first few milliseconds, where a flute takes 60 ms
#: to get there and a string section 30. A wall of noise that starts instantly
#: reads as "too loud", and in a mix it is what masks everything else, so these
#: are the one family shaped at bake time: a slow onset and a few dB of headroom.
#: Nothing else is touched -- a gunshot or a fret noise is a percussive effect
#: whose whole point is the transient.
AMBIENCE = {122, 124, 126}


def shape_of(preset: Preset, fade: float, gain: float) -> tuple[float, float]:
    """The ``(fade-in seconds, linear gain)`` a preset's samples are baked with."""
    if preset.bank == 0 and preset.program in AMBIENCE:
        return fade, gain
    return 0.002, 1.0


def peak_rss() -> float:
    """This process's peak resident set size, in bytes.

    `ru_maxrss` is bytes on macOS and kilobytes on Linux, and a bake that
    quietly grows past a gigabyte is how a 16 GB machine ends up in swap --
    the caller checks this between presets and stops.
    """
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return float(peak) * (1024.0 if sys.platform == "linux" else 1.0)


def lead_of(pcm: array) -> int:
    """How many frames of digital silence the sample starts with.

    A sample that begins with 20-30 ms of nothing is heard as a *late note*, and
    `LX5_GM2_Complete` ships one on almost every sample (measured: 17 to 33 ms,
    where `MS_Basic` starts within a millisecond). The threshold is 0.1% of the
    sample's peak, so a slow *attack* -- a string section, a pad -- is not
    touched; only frames that are actually silent are skipped. A quarter of the
    sample is the most that can be skipped, which is what keeps a sample that is
    mostly silence from becoming nothing.
    """
    peak = max((abs(value) for value in pcm), default=0)
    if peak <= 0:
        return 0
    floor = max(1, int(peak * 0.001))
    for i, value in enumerate(pcm):
        if abs(value) > floor:
            return min(i, len(pcm) // 4)
    return 0


def bake(sf2: Sf2, sample: Sample, loop_mode: int, seconds: float,
         fade_in: float = 0.002, gain: float = 1.0,
         skip_lead: bool = True) -> tuple[array, bool]:
    """``attack + loop repeated`` for a looped zone, the sample as-is otherwise."""
    pcm = pcm_of(sf2, sample)
    lead = lead_of(pcm) if skip_lead else 0
    if lead:
        pcm = pcm[lead:]
    extended = False
    if loop_mode in (1, 3) and sample.has_loop:
        ls = max(0, sample.loop_start - sample.start - lead)
        le = max(ls, sample.loop_end - sample.start - lead)
        loop = pcm[ls:le]
        target = max(len(pcm), int(seconds * sample.rate))
        attack = pcm[:ls]
        need = target - len(attack)
        if loop and need > 0:
            body = array("h")
            for _ in range(need // len(loop) + 1):
                body.extend(loop)
            pcm = attack + body[:need]
            extended = True
    _fade(pcm, sample.rate, fade_in, gain)
    return pcm, extended


def _fade(pcm: array, rate: int, fade_in: float = 0.002, gain: float = 1.0) -> None:
    """Ramp the first ``fade_in`` seconds up from silence, then trim the level.

    The 2 ms default is an anti-click ramp, not an envelope: a piano or a flute
    brings its own attack and lengthening this would round it off. ``fade_in`` is
    how an *ambience* sample -- which has no attack of its own, only a step from
    silence to a wall of noise -- is given one. ``gain`` is the level trim that
    keeps that wall from masking the instruments.
    """
    start = min(len(pcm), int(max(fade_in, 0.002) * rate))
    for i in range(start):
        pcm[i] = int(pcm[i] * (i / start))
    fade_out = min(len(pcm), int(0.020 * rate))
    if fade_out:
        for i in range(fade_out):
            idx = len(pcm) - 1 - i
            pcm[idx] = int(pcm[idx] * (i / fade_out))
    if gain != 1.0:
        # Clamped, because the buffer is int16 and a trim that lifts a sample
        # near full scale would otherwise raise on the first over-range value.
        # A bake is allowed to be loud; it is not allowed to wrap.
        for i in range(len(pcm)):
            value = int(pcm[i] * gain)
            if value > 32767:
                value = 32767
            elif value < -32768:
                value = -32768
            pcm[i] = value


#: Some fonts do not record a drum, they record a *kit loop*: LX5's kits are
#: 1.6 s slices, so the sample behind key 36 holds the kick, goes silent, and
#: then plays the next hit at 1.3 s. Playing that file for one hit is heard as a
#: second, wrong drum on every hit -- the "two drums where there is one" bug.
#: A hit is over once the signal has stayed this far below its own peak for this
#: long, and a percussion sample is cut there (see `one_shot`).
ONE_SHOT_DB = -40.0
ONE_SHOT_GAP = 0.06


def one_shot(pcm: array, rate: int) -> array:
    """Cut a percussion sample at the end of its first hit.

    The tail is faded out over 10 ms so the new end is not a click. A sample
    that never goes quiet -- a crash with a two-second decay, a recording with
    a noise floor -- is left alone: the test is a *sustained* silence, not a dip,
    and nothing is cut before the first hit has been heard.
    """
    if not pcm:
        return pcm
    step = max(1, int(rate * 0.005))          # a 5 ms window
    stop = min(len(pcm), int(rate * 0.25))    # the peak is always in the attack
    peak = 0.0
    for i in range(0, stop, step):
        block = pcm[i:i + step]
        acc = 0.0
        for value in block:
            acc += value * value
        rms = (acc / len(block)) ** 0.5
        if rms > peak:
            peak = rms
    if peak <= 0:
        return pcm
    floor = peak * 10 ** (ONE_SHOT_DB / 20)
    quiet = int(ONE_SHOT_GAP * rate)
    heard = False
    run = 0
    end = len(pcm)
    for i in range(0, len(pcm), step):
        block = pcm[i:i + step]
        acc = 0.0
        for value in block:
            acc += value * value
        rms = (acc / len(block)) ** 0.5
        if rms > floor:
            heard = True
            run = 0
        elif heard:
            run += len(block)
            if run >= quiet:
                end = i + len(block) - run
                break
    if end >= len(pcm) - int(0.02 * rate):
        return pcm
    cut = pcm[:end]
    fade = min(len(cut), int(0.010 * rate))
    for k in range(fade):
        idx = len(cut) - 1 - k
        cut[idx] = int(cut[idx] * (k / fade))
    return cut


def write_wav(path: Path, pcm: array, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = array("h", pcm)
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(data.tobytes())


# -------------------------------------------------------------- scratch piano

#: Where Scratch's own instrument samples live. The music extension plays them
#: through its own engine, which caps a project at 30 simultaneous notes on
#: scratch.mit.edu (`CONCURRENCY_LIMIT`, enforced when `miscLimits` is on) --
#: far below what a MIDI needs. Baking the same eight multi-samples into this
#: bank instead keeps the sound and drops the limit: they go through the same
#: voice system as every other preset.
MUSIC_ASSETS = Path("scratch-vm-develop/src/extensions/scratch3_music/assets/instruments/1-piano")

#: The multi-samples the music extension uses for its piano, and the note each
#: one is recorded at.
PIANO_SAMPLES = (24, 36, 48, 60, 72, 84, 96, 108)

#: GM programs 0..7 are the piano family: three acoustics, two electrics, a
#: harpsichord and a clavinet. They are the ones `MIDI_INSTRUMENTS` maps onto
#: Scratch's piano as well.
PIANO_PROGRAMS = range(8)


class DecoderMissing(RuntimeError):
    pass


def decode_audio(path: Path, out: Path) -> tuple[int, array]:
    """An MP3 to mono 16-bit PCM, with whatever the machine has.

    Scratch ships its instrument samples as MP3. There is no MP3 decoder in the
    standard library, so this shells out to `afconvert` (macOS) or `ffmpeg`; a
    machine with neither keeps the sound font's piano and says so.
    """
    import subprocess

    out.parent.mkdir(parents=True, exist_ok=True)
    if shutil.which("afconvert"):
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@44100", "-c", "1",
                        str(path), str(out)], check=True, capture_output=True)
    elif shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path),
                        "-ac", "1", "-ar", "44100", "-sample_fmt", "s16", str(out)],
                       check=True, capture_output=True)
    else:
        raise DecoderMissing(
            "no MP3 decoder found: install ffmpeg, or leave --piano off to keep "
            "the sound font's piano")
    with wave.open(str(out), "rb") as handle:
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    pcm = array("h")
    pcm.frombytes(frames)
    if sys.byteorder == "big":
        pcm.byteswap()
    return rate, pcm


PIANO_SPRITE = "synth.piano"


def _encode_mp3(wav: Path, mp3: Path, bitrate: int) -> None:
    """A WAV to mono MP3, with ffmpeg. macOS's `afconvert` cannot encode MP3."""
    import subprocess

    if not shutil.which("ffmpeg"):
        raise DecoderMissing(
            "no MP3 encoder found: install ffmpeg, or pass --mp3 0 to keep WAV")
    mp3.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav),
                    "-ac", "1", "-c:a", "libmp3lame", "-b:a", f"{bitrate}k", str(mp3)],
                   check=True, capture_output=True)
    wav.unlink()


def _trim(pcm: array, rate: int, seconds: float) -> array:
    """`pcm` cut to `seconds`, with a 15 ms fade so the cut cannot click.

    A piano sample has a long tail and the release envelope in the voice script
    finishes what is left, but a cut in the middle of a cycle is a step in the
    waveform -- a click on *every* note. The fade is at the end and short enough
    to be inaudible on its own.
    """
    keep = min(len(pcm), int(rate * seconds))
    if keep < len(pcm):
        fade = min(int(rate * 0.015), keep)
        for i in range(fade):
            pcm[keep - fade + i] = int(pcm[keep - fade + i] * (fade - i) / fade)
        pcm = pcm[:keep]
    return pcm


def substitute_keys(report: dict, sound_files: dict, out: Path,
                    samples: list[tuple[int, Path]], trim: float = 2.5,
                    mp3_bitrate: int = 96, label: str = "keys") -> int:
    """Point the piano programs at a per-note or multi-sample piano.

    ``samples`` is ``(midi note, file)``, one entry per *slot*: the slot order is
    the file order, and a note the set does not cover is played by the nearest
    slot with the difference as a pitch correction -- so eight multi-samples and
    128 per-note samples take the same path here.

    Sounds are named by *slot*, not by the note each sample was recorded at: the
    voice script plays ``"s" + <slot>`` and the note -> slot table stores the
    ordinal. Every other preset in the bank is named that way too, so a
    per-note name here is a sprite whose sounds all fail to resolve -- silent
    piano, no error anywhere.
    """
    sprite = PIANO_SPRITE
    folder = out / "sounds" / sprite
    if folder.exists():
        for stale in folder.iterdir():
            stale.unlink()               # a re-bake with a different layout
    notes = [note for note, _ in samples]
    files = []
    for slot, (recorded, path) in enumerate(samples):
        if not path.exists():
            raise SystemExit(f"{path} is missing; point --piano/--keys at the piano samples")
        wav = folder / f"s{slot}.wav"
        rate, pcm = decode_audio(path, wav)
        pcm = _trim(pcm, rate, trim)
        write_wav(wav, pcm, rate)
        target = wav
        if mp3_bitrate > 0:
            target = folder / f"s{slot}.mp3"
            _encode_mp3(wav, target, mp3_bitrate)
        files.append({"name": f"s{slot}", "file": (Path("sounds") / sprite / target.name).as_posix(),
                      "rate": rate, "frames": len(pcm), "source": f"{label}/{path.name}",
                      "extended": False})
    report["sprites"][sprite] = {
        "sounds": files,
        "count": len(files),
        "bytes": sum((out / f["file"]).stat().st_size for f in files),
    }
    # `render_classes` walks this, so the sprite's imports and its copy of the
    # voice script are written from here like any other
    sound_files[sprite] = files
    replaced = 0
    for preset in report["presets"]:
        if preset["bank"] != 0 or preset["program"] not in PIANO_PROGRAMS:
            continue
        preset["sprite"] = sprite
        preset["sustaining"] = True
        preset["notes"] = []
        for note in range(128):
            nearest = min(range(len(notes)), key=lambda i: abs(notes[i] - note))
            preset["notes"].append([nearest, round(note - notes[nearest], 2)])
        replaced += 1
    return replaced


def substitute_piano(report: dict, sound_files: dict, out: Path, source: Path,
                     trim: float = 2.5) -> int:
    """Scratch's own eight piano multi-samples, as the music extension has them."""
    samples = [(note, source / f"{note}.mp3") for note in PIANO_SAMPLES]
    return substitute_keys(report, sound_files, out, samples, trim, mp3_bitrate=0,
                           label="music/1-piano")


def read_key_samples(source: Path, base: int = 0) -> list[tuple[int, Path, str]]:
    """``(note, extracted file, original name)`` for a per-key sample set.

    Two layouts, both of them something a real project ships: a directory of
    ``1.wav`` .. ``128.wav``, and an ``.sb3`` whose sprite has one sound per key
    named that way (the 3D keyboard example does exactly this -- its ``発音機構``
    sprite is 128 samples, one per MIDI note, and ``1.wav`` is note 0).
    """
    import zipfile

    found: list[tuple[int, Path, str]] = []
    if source.is_dir():
        for path in sorted(source.iterdir()):
            if path.suffix.lower() not in (".wav", ".mp3", ".ogg"):
                continue
            if not path.stem.isdigit():
                raise SystemExit(f"{path.name}: a per-key set needs the samples named by number")
            found.append((base + int(path.stem) - 1, path, path.name))
    else:
        import json
        import tempfile

        temp = Path(tempfile.mkdtemp(prefix="piano-keys-"))
        with zipfile.ZipFile(source) as archive:
            project = json.loads(archive.read("project.json"))
            best = None
            for target in project["targets"]:
                sounds = target.get("sounds") or []
                named = [x for x in sounds if str(x.get("name", "")).isdigit()]
                if named and (best is None or len(named) > len(best[0])):
                    best = (named, target["name"])
            if best is None:
                raise SystemExit(f"{source.name}: no sprite with sounds named by number")
            named, sprite_name = best
            for sound in named:
                member = sound.get("md5ext") or sound.get("assetId")
                path = temp / f"{sound['name']}{Path(member).suffix}"
                path.write_bytes(archive.read(member))
                found.append((base + int(sound["name"]) - 1, path, f"{sprite_name}/{sound['name']}"))
    found.sort(key=lambda item: item[0])
    return found


# ----------------------------------------------------------------- grouping

FAMILIES = [
    # Program 0 first and alone: a real concert piano is a sample per key, so it
    # is twenty times the size of the other instruments in its family and mixing
    # it in would put two hundred sounds on one sprite.
    (0, 0, "gm.p"),  # the piano
    (1, 15, "gm.a"),  # chromatic percussion, organ point
    (16, 31, "gm.b"),  # organ, guitar
    (32, 47, "gm.c"),  # bass, solo strings
    (48, 63, "gm.d"),  # ensemble, brass
    (64, 79, "gm.e"),  # reed, pipe
    (80, 103, "gm.f"),  # synth lead/pad/fx
    (104, 127, "gm.g"),  # ethnic, percussive, sfx
]


#: The General MIDI families, as program spans. A bank that carries a few dozen
#: programs cannot carry all 128, so a program it does not have borrows one from
#: its *own* family: a marimba played by a vibraphone is a mallet, played by the
#: bank's first preset (a piano) it is a different instrument entirely, which is
#: exactly what "the marimba became a piano" sounded like.
FAMILY_SPANS = [
    (0, 7), (8, 15), (16, 23), (24, 31), (32, 39), (40, 47), (48, 55),
    (56, 63), (64, 71), (72, 79), (80, 87), (88, 95), (96, 103), (104, 111),
    (112, 119), (120, 127),
]


def family_span(program: int) -> tuple[int, int]:
    for lo, hi in FAMILY_SPANS:
        if lo <= program <= hi:
            return lo, hi
    return 0, 127


def nearest_program(presets: dict[int, dict], program: int) -> dict | None:
    """The closest program the bank *does* carry, preferring the same family."""
    if program in presets:
        return presets[program]
    lo, hi = family_span(program)
    in_family = [(abs(candidate - program), candidate) for candidate in presets if lo <= candidate <= hi]
    if in_family:
        return presets[min(in_family)[1]]
    return None


def family_of(preset: Preset) -> str:
    if preset.bank == 128:
        return "gm.h"
    for lo, hi, name in FAMILIES:
        if lo <= preset.program <= hi:
            return name
    return "gm.g"


def is_sustaining(preset: Preset) -> bool:
    if preset.bank == 128:
        return False
    program = preset.program
    if program < 16 or 24 <= program < 40 or 104 <= program < 120:
        return False
    return True


def sound_name(slot: int) -> str:
    return f"s{slot}"


# -------------------------------------------------------------------- build


def build(args) -> int:
    sf2 = Sf2(Path(args.sf2).expanduser())
    wanted = _select_presets(sf2, args.banks, args.programs, args.kits)
    # A kit can come from another font. The drum map is the one part of a sound
    # font that cannot be checked by ear from here: a kit whose samples are
    # slices of a performance (LX5's are) still *looks* like a GM kit in the
    # zone table, so the drums are taken from a font whose samples are named
    # "Std Kick", "Hi-Hat Closed", "Crsh 1" -- which is a mapping that can be
    # read. `owner` says which font a preset's zones, samples and gains come
    # from.
    owner = {id(preset): sf2 for preset in wanted}
    if getattr(args, "piano_from", None):
        # A piano from another font, in place of the main font's program 0. A
        # concert piano is recorded one sample per key (this one: two velocity
        # layers over all 128), which no GM font that carries a hundred
        # instruments can afford -- so the *piano* comes from a piano.
        piano = Sf2(Path(args.piano_from).expanduser())
        want = int(getattr(args, "piano_program", 0) or 0)
        donor = next((p for p in piano.presets if p.bank == 0 and p.program == want), None)
        if donor is None:
            raise SystemExit(f"{args.piano_from}: no program {want} in bank 0")
        wanted = [p for p in wanted if not (p.bank == 0 and p.program == 0)]
        donor.program = 0
        donor.bank = 0
        wanted = [donor] + wanted
        owner[id(donor)] = piano
        if args.keys and donor.program == 0:
            # `--keys` is a *thinning* of an unknown font; a piano recorded per
            # key is the point of this flag, so it is not thinned unless the
            # caller asks (`--piano-keys`).
            pass
    if args.drums_from:
        drums = Sf2(Path(args.drums_from).expanduser())
        # The same `--kits` list, applied to the drum font. `MS_Basic` keeps 37
        # kits -- Standard 1-7, Room 1-7, Jazz 1-4, marching -- and baking all
        # of them is four times the drums anyone asked for.
        every_kit = args.kits is not None and args.kits.strip().lower() == "all"
        kit_set = _numbers(args.kits) if args.kits is not None else {0}
        kits = [p for p in drums.presets
                if p.bank == PERCUSSION_BANK and (every_kit or p.program in kit_set)]
        wanted = [p for p in wanted if p.bank != PERCUSSION_BANK] + kits
        for preset in kits:
            owner[id(preset)] = drums
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    sound_id: dict[tuple[str, int, int, float], int] = {}
    sound_files: dict[str, list[dict]] = {}
    rows = []
    for preset in wanted:
        if peak_rss() > args.max_rss * 1e9:
            raise SystemExit(
                f"  the bake passed {args.max_rss:.1f} GB resident "
                f"({peak_rss() / 1e9:.2f} GB): lower --keys, lower --trim, or carry "
                f"fewer programs")
        source = owner[id(preset)]
        table = source.lut(preset, args.velocity)
        if preset.bank != 128 and preset.program == 0 and getattr(args, "piano_keys", None) is not None:
            if args.piano_keys:
                table = thin_table(table, args.piano_keys, args.max_gap)
        elif preset.bank != 128 and preset.program == 0 and id(preset) in owner and owner[id(preset)] is not sf2:
            pass
        elif preset.bank != 128 and args.keys:
            table = thin_table(table, args.keys, args.max_gap)
        if all(sample < 0 for sample, _, _, _ in table):
            continue
        sprite = "synth." + family_of(preset)
        length = args.sustain if is_sustaining(preset) else args.decay
        slots = []
        fade_in, gain = shape_of(preset, args.fx_fade, args.fx_gain)
        # The borrowed piano is recorded quieter than the GM families it has to
        # play with, and a piano under a band is simply not there -- measured in
        # this bank, its median peak is -17.7 dBFS where the melodic families sit
        # at -11.7, so the whole family is lifted here, at bake time, by
        # `--piano-gain-db`. Bake time and not play time on purpose: a play-time
        # trim would clamp the loud notes at 100 and flatten the dynamics, and
        # this way the source font is never touched.
        if getattr(args, "piano_from", None) and preset.bank != PERCUSSION_BANK \
                and preset.program == 0:
            gain = gain * 10 ** (args.piano_gain_db / 20.0)
        for sample_index, semis, loop_mode, attenuation in table:
            if sample_index < 0:
                slots.append([-1, 0])
                continue
            # The font's own level, only when asked for. Both fonts here keep
            # their samples level-matched (every one of them peaks near full
            # scale at a similar RMS) and write zone levels that do not describe
            # that mix at all -- `MS_Basic`'s piano says -14 dB and its fast
            # strings -42 dB, which would bury the strings under a tenth of the
            # piano's level. So the samples are used as recorded, and
            # `--attenuation` is there for a font that really means it.
            level = source.gain_of(attenuation) if args.attenuation else 1.0
            if level <= 0:
                slots.append([-1, 0])
                continue
            # The shape is part of the key: the same sample baked as an ambience
            # and as a note is two different files, and a slot is a file -- and a
            # drum is cut to one hit where a note is not, so the kit flag is in
            # the key too.
            drum = preset.bank == 128 and not args.keep_whole
            key = (sprite, sample_index, loop_mode, float(length), fade_in, gain * level, drum)
            if key not in sound_id:
                sample = source.samples[sample_index]
                pcm, extended = bake(source, sample, loop_mode, float(length), fade_in, gain * level,
                                    skip_lead=not args.keep_lead)
                if drum:
                    pcm = one_shot(pcm, sample.rate)
                if args.trim > 0:
                    pcm = _trim(pcm, sample.rate, args.trim)
                slot = len(sound_files.setdefault(sprite, []))
                sound_id[key] = slot
                rel = Path("sounds") / sprite / f"{sound_name(slot)}.wav"
                frames = len(pcm)
                write_wav(out / rel, pcm, sample.rate)
                sound_files[sprite].append(
                    {
                        "name": sound_name(slot),
                        "file": rel.as_posix(),
                        "rate": sample.rate,
                        "frames": frames,
                        "source": sample.name,
                        "extended": extended,
                    }
                )
                # One sample at a time: the array is the largest thing here and
                # the next preset allocates the same amount again.
                del pcm
                if sample_index % 64 == 0:
                    gc.collect()
            slots.append([sound_id[key], semis])
        rows.append(
            {
                "bank": preset.bank,
                "program": preset.program,
                "name": preset.name,
                "sprite": sprite,
                "sustaining": is_sustaining(preset),
                "notes": slots,
            }
        )

    # Whether each slot may be replayed to continue a note. A slot is a
    # fabricated sustain only if the sample was looped out *and* the preset that
    # chooses it is a sustaining instrument; the banks' families mix the two (an
    # organ and a guitar are both programs 16..31), so this cannot be decided per
    # sprite. A slot any non-sustaining preset uses is 0 -- a stopped note is a
    # smaller lie than a bell that re-strikes itself.
    sustain_of = {}
    for row in rows:
        flags = sustain_of.setdefault(row["sprite"], {})
        for slot, _semis in row["notes"]:
            if slot < 0:
                continue
            flags[slot] = flags.get(slot, True) and row["sustaining"]
    for sprite, flags in sustain_of.items():
        for slot, sound in enumerate(sound_files.get(sprite, [])):
            sound["retrigger"] = bool(sound.get("extended")) and flags.get(slot, False)

    report = {
        "source": str(Path(args.sf2).expanduser()),
        "velocity": args.velocity,
        "seconds": {"sustain": args.sustain, "decay": args.decay},
        "sprites": {
            sprite: {
                "sounds": sounds,
                "count": len(sounds),
                "bytes": sum((out / s["file"]).stat().st_size for s in sounds),
            }
            for sprite, sounds in sorted(sound_files.items())
        },
        "presets": rows,
    }
    if args.piano:
        try:
            replaced = substitute_piano(report, sound_files, out, Path(args.piano).expanduser())
            print(f"  piano: Scratch's own samples on {replaced} presets -> out/sounds/synth.piano")
        except DecoderMissing as exc:
            print(f"  piano: keeping the sound font's ({exc})")
    (out / "bank.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    map_source, map_info = render_map(report, out, args.prefix)
    (out / "map.jsw").write_text(map_source, encoding="utf-8")
    print(f"  lookup table {map_info['entries']:,} entries -> {out / 'map.jsw'}")
    print(f"  peak memory {peak_rss() / 1e9:.2f} GB")
    (out / "synth.gm.jsw").write_text(
        render_classes(sound_files, args.voice, args.prefix, voice_piano(args)),
        encoding="utf-8")
    print(summary(report, out))
    return 0


def voice_piano(args) -> str | None:
    return getattr(args, "voice_piano", None)


def piano(args) -> int:
    """Re-bake *only* the piano of a bank that has already been built.

    The rest of the bank is 449 samples that took a SoundFont to produce; the
    piano is the one family whose source is a project, not a font. Doing it in
    place means a new piano does not need the font at all -- which matters,
    because the font the bank was made from is not always still on the machine.
    """
    out = Path(args.bank).expanduser()
    manifest = out / "bank.json"
    if not manifest.exists():
        raise SystemExit(f"{manifest} is missing; bake the bank first (make np5-bank)")
    report = json.loads(manifest.read_text(encoding="utf-8"))
    sound_files = {sprite: info["sounds"] for sprite, info in report["sprites"].items()}
    source = Path(args.keys).expanduser()
    found = read_key_samples(source, args.base)
    if not found:
        raise SystemExit(f"{source}: no samples")
    samples = [(note, path) for note, path, _ in found]
    replaced = substitute_keys(report, sound_files, out, samples, args.trim,
                               args.mp3, label=source.name)
    report["source"] = report.get("source", "") if args.keep_source else f"{source} (+ {report.get('source', '')})"
    manifest.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    map_source, map_info = render_map(report, out, args.prefix)
    (out / "map.jsw").write_text(map_source, encoding="utf-8")
    (out / "synth.gm.jsw").write_text(
        render_classes(sound_files, args.voice, args.prefix, voice_piano(args)), encoding="utf-8")
    info = report["sprites"][PIANO_SPRITE]
    print(f"  piano: {len(samples)} samples on {replaced} presets, "
          f"{info['bytes'] / 1e6:.2f} MB, slots {found[0][0]}..{found[-1][0]}")
    print(summary(report, out))
    return 0


def _numbers(spec: str) -> set[int]:
    """`0-15,24,40` -> {0..15, 24, 40}. Empty or `all` is every number."""
    out: set[int] = set()
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part[1:]:
            lo, _, hi = part.partition("-")
            out.update(range(int(lo), int(hi) + 1))
        else:
            out.add(int(part))
    return out


def thin_table(table: list[tuple[int, float, int, float]], keep: int,
               max_gap: float = 12.0) -> list[tuple[int, float, int, float]]:
    """At most `keep` distinct samples per preset, spread across the keys.

    A sampled instrument is one recording per few keys; a big font records one
    per key, or per key *and* velocity layer, and `LX5_GM2_Complete` is 6603
    samples of six seconds each. A bank of a hundred instruments cannot carry
    that, but it can carry eight samples an instrument: this keeps every
    `len/keep`-th one and re-points the notes between them at the nearest kept
    sample with the difference as a pitch correction -- exactly what a sampler
    does with one sample across four keys.

    `keep` is a *floor*, not a promise: a sample stretched more than `max_gap`
    semitones is a different instrument, and the bank's allocator will happily
    reach that far to find a free slot -- one vibraphone note came out 41
    semitones down and read as a piano. So when the `keep` picks leave a wider
    gap, the samples in between are kept too. An instrument that only covers
    four octaves still gets its four; one that covers the whole keyboard gets
    as many as twelve semitones of stretch require.

    `keep <= 0` is "all of them". A drum kit is never thinned: every key of a
    kit is a different drum, not a pitch of one.
    """
    if keep <= 0:
        return table
    meta: dict[int, tuple[int, float]] = {}
    order: list[int] = []
    first: dict[int, tuple[int, float]] = {}
    for note, (sample, semis, loop_mode, attenuation) in enumerate(table):
        if sample < 0:
            continue
        if sample not in meta:
            meta[sample] = (loop_mode, attenuation)
            first[sample] = (note, semis)
            order.append(sample)
    if len(order) <= keep:
        return table
    if keep == 1:
        picks = [order[0]]
    else:
        picks = [order[round(i * (len(order) - 1) / (keep - 1))] for i in range(keep)]
    root_of = {sample: first[sample][0] - first[sample][1] for sample in picks}
    if max_gap > 0:
        # Fill the gaps the picks left: a note whose nearest kept sample is more
        # than `max_gap` away keeps its own.
        extra = set()
        for sample, (note, semis) in first.items():
            if sample in root_of:
                continue
            nearest = min(picks, key=lambda pick: abs(root_of[pick] - note))
            if abs(root_of[nearest] - note) > max_gap:
                extra.add(sample)
        for sample in sorted(extra):
            picks.append(sample)
            root_of[sample] = first[sample][0] - first[sample][1]
    out: list[tuple[int, float, int, float]] = []
    for note, (sample, semis, loop_mode, attenuation) in enumerate(table):
        if sample < 0:
            out.append((-1, 0.0, 0, 0.0))
            continue
        best = min(picks, key=lambda pick: abs(root_of[pick] - note))
        loop_mode, attenuation = meta[best]
        out.append((best, note - root_of[best], loop_mode, attenuation))
    return out


def _select_presets(sf2: Sf2, banks: str, programs: str | None = None,
                    kits: str | None = None) -> list[Preset]:
    if banks == "all":
        wanted = list(sf2.presets)
    else:
        keep = _numbers(banks)
        wanted = [p for p in sf2.presets if p.bank in keep]
    if programs and programs.strip().lower() != "all":
        keep = _numbers(programs)
        # `--programs` is the *melodic* list; a drum kit is chosen by `--kits`,
        # because the same program number is a different thing in bank 128 --
        # a list that carries the melodic 24, 25, 32 and 40 would otherwise bake
        # four drum kits nobody asked for, and a kit is sixty samples.
        every_kit = kits is not None and kits.strip().lower() == "all"
        kit_set = _numbers(kits) if kits is not None else {0}
        wanted = [p for p in wanted
                  if (p.bank == 128 and (every_kit or p.program in kit_set))
                  or (p.bank != 128 and p.program in keep)]
    return wanted


#: The most a zone may really be turned down. SoundFont attenuation is unsigned
#: centibels and 1440 (144 dB) is the end of the range, but the fonts here write
#: the maximum 16-bit value -- 6553 dB -- wherever a zone has no level of its
#: own, which is *most* of `gm.sf2`'s zones and the kick drum of `MS_Basic`'s
#: standard kit. A number past `LOUDEST_DB` is therefore read as "no level
#: given", not as silence; a value under it is the font's mix and is applied.
MUTED_DB = 60.0

#: A sound font keeps its drum kits in this bank, whatever the MIDI said.
PERCUSSION_BANK = 128

#: Roland's GM2 percussion map: the kit a file picks with CC32 when CC0 is 120,
#: and the program the *font* usually keeps it at. Not ``kit * 8`` all the way --
#: kit 4 is the analog/TB-303-ish kit at 25 and kit 8 is SFX at 56, while 4 * 8
#: would be the jazz kit's neighbour and 8 * 8 does not exist in a GM font.
GM2_KITS = (0, 8, 16, 24, 25, 32, 40, 48, 56)


def kit_program(programs, kit: int) -> int | None:
    """The percussion program a GM2 kit number asks for, in a bank's programs.

    Files disagree about what CC32 on a drum channel means: GM2 numbers the kit
    (0 standard, 1 room, 3 electronic, ...), while a file written for a sound
    font sends the *program* the kit sits at. So the GM2 table answers first and
    the raw number is only tried when the table's answer is a program this font
    does not carry -- a font with only the standard kit still plays a file that
    asks for the electronic one, on the nearest kit it has.
    """
    programs = set(programs)
    if not programs:
        return None
    target = GM2_KITS[kit] if kit < len(GM2_KITS) else kit * 8
    if target in programs:
        return target
    if kit in programs:
        return kit
    return min(programs, key=lambda candidate: (abs(candidate - target), candidate))


def percussion_program(programs, program: int, lsb: int = 0) -> int | None:
    """The kit program a drum channel's (program change, CC32) asks for.

    The two ways a file picks a kit have to coexist: GS and XG send a program
    change on the drum channel, GM2 puts the kit number in CC32 and leaves the
    program at 0. A program change that is *not* 0 is therefore the newer
    statement of the two and wins -- an XG file changes kits mid-song that way,
    and a GM2 file's program is 0 anyway, which means "no opinion" here.
    """
    programs = set(programs)
    if not programs:
        return None
    # A kit number the font does not have is a *name* it does not know, not a
    # point on a scale: 鳥の詩 asks for program 30 on the drum channel, and the
    # nearest kit in gm.sf2 is 25 (TR-808) -- whose samples are a marimba and a
    # xylophone, so the kick came out as a marimba. A synth keeps the kit it was
    # already on; this plays the standard one, which is the kit every GM file
    # starts from.
    standard = 0 if 0 in programs else min(programs)
    if program:
        return program if program in programs else standard
    if lsb:
        return kit_program(programs, lsb)
    return standard


#: The bank select value that means "percussion" -- 120 is GM2's, and XG spells
#: the drum kits 126/127, so anything from 120 up is a kit here.
PERCUSSION_MSB = 120


def bank_page(banks: list[int], msb: int, lsb: int) -> int:
    """The page a channel's bank select names, sent or not.

    A sound font only carries the banks it has. A file asking for GM2's
    variation bank (CC0 0, CC32 1) in a font with no variation sounds the base
    program of that bank rather than falling silent, which is what every
    synthesiser that does not implement variations does.

    The percussion bank is never the answer for a melodic request: a sound font
    keeps its kits at bank 128, which is also what `1 * 128` looks like, and a
    file asking for MIDI bank 1 in a font with drums would otherwise play a drum
    kit on a melodic channel.
    """
    if msb >= PERCUSSION_MSB:
        return PERCUSSION_BANK if PERCUSSION_BANK in banks else min(banks)
    melodic = [bank for bank in banks if bank != PERCUSSION_BANK] or list(banks)
    for candidate in (msb * 128 + lsb, msb * 128, 0):
        if candidate in melodic:
            return candidate
    return melodic[0]


def run_length(values: list) -> tuple[list[int], list[int], list]:
    """(start, length, value) triples for a long, mostly-repetitive table.

    Two kinds of run, and the second is what makes this worth doing: a *flat* run
    is the same value on every key (a preset's four keys to a sample, a `-1` for
    every key of a kit with nothing on it), and a *climbing* run is one more than
    the key before (a preset that has a sample for every note). The length is
    signed: positive is climbing, negative is flat, so the loader reads one list
    instead of two.

    Starts are 1-based to match a Scratch list index.
    """
    at: list[int] = []
    length: list[int] = []
    vals: list = []
    i = 0
    n = len(values)
    while i < n:
        j = i
        while j + 1 < n and values[j + 1] == values[j] + 1:
            j += 1
        if j - i >= 2:
            at.append(i + 1)
            length.append(j - i + 1)
            vals.append(values[i])
            i = j + 1
            continue
        j = i
        while j + 1 < n and values[j + 1] == values[i]:
            j += 1
        at.append(i + 1)
        length.append(-(j - i + 1))
        vals.append(values[i])
        i = j + 1
    return at, length, vals


def render_map(report: dict, out: Path, prefix: str = "bank/") -> tuple[str, dict]:
    """The lookup a *runtime* loader needs: (bank, program, note) -> sample.

    A build-time conversion resolves this per note and can forget the table. A
    project that parses a MIDI after it has loaded cannot, so the same answer is
    written out as two lists: ``Bank.voice`` packs ``sprite * 100000 + slot`` --
    both are small integers -- and ``Bank.semis`` is the pitch correction. The
    index is ``(page * 128 + program) * 128 + note``, one-based, where ``page``
    is a bank of the font in sorted order -- melodic first, percussion last.
    ``Bank.pageMsb``/``Bank.pageLsb`` say which CC0/CC32 pair reaches each page
    (the percussion page answers to 120, the number GM2 gives the drum kits),
    and ``Bank.kitMap`` turns a kit number into a program for that page.

    A program the sound font does not have falls back the way the converter
    does: the nearest preset of the same family, in the same bank. A slot past
    the end is a note the preset cannot reach at all, which is a piano's lowest
    octave, and it points at slot 0 with the correction that covers it.

    A note the preset has *no* sample for at all -- a drum kit's notes outside
    its range -- is written as ``-1`` rather than as an index. Slot 0 is a real
    sample, so 0 cannot say "nothing"; the loader reads the -1 and drops the
    note instead of asking for a sample that is not there.
    """
    by_bank: dict[int, dict[int, dict]] = {}
    for preset in report["presets"]:
        by_bank.setdefault(preset["bank"], {}).setdefault(preset["program"], preset)
    sprites = sorted(report["sprites"])
    # The pages a runtime loader can reach: every bank the font carries, in
    # order, which for a GM font is the melodic bank and the percussion one and
    # for a font with variations is those plus their variants. A loader knows
    # only the channel and the bank select it has seen, so the page it wants is
    # the `(msb, lsb)` pair written out below, not this index.
    banks = sorted(by_bank)

    # (sprite, slot) -> the note it sounds with no pitch effect. Shared by the
    # build-time allocator (`midi_to_fl2.bank_slots`) and by the runtime one:
    # the same table in both places is what keeps a pasted song and a baked one
    # sounding the same. The first preset to use a slot wins, which is the same
    # `setdefault` the converter does.
    roots: dict[tuple[int, int], float] = {}
    for preset in report["presets"]:
        sprite = sprites.index(preset["sprite"])
        for note, (slot, semis_) in enumerate(preset["notes"]):
            if int(slot) >= 0:
                roots.setdefault((sprite, int(slot)), round(note - float(semis_), 3))

    voice: list[int] = []
    semis: list[float] = []
    # The runtime allocator's half of the same answer: for every (bank,
    # program), the slots it may use and the root each one sounds at. A pasted
    # song has to allocate a slot per note just as `midi_to_fl2.apply_bank` does
    # for a bake -- scratch-audio keeps one player per sound per sprite, so two
    # notes on one slot are not polyphony, the second stops the first.
    prog_sprite: list[int] = []
    prog_start: list[int] = []
    prog_count: list[int] = []
    flat_slots: list[int] = []
    flat_roots: list[float] = []
    # The drum side of the same question. A kit is picked by CC32 on a drum
    # channel, and what a number means there is the GM2 table -- so the answer
    # is resolved here, once per kit, instead of in blocks at run time. Only the
    # percussion page has anything to say; every other page gets the identity,
    # where a kit select on a channel a file made percussive itself is harmless.
    kit_map: list[int] = []
    for bank in banks:
        presets = by_bank.get(bank) or {}
        default = presets.get(0) or next(iter(presets.values()), None)
        percussion = bank == PERCUSSION_BANK
        for kit in range(128):
            if percussion:
                kit_map.append(kit_program(presets, kit) or 0)
            else:
                kit_map.append(kit)
        for program in range(128):
            # A kit the font does not carry is *not* the nearest kit: kit
            # numbers are names, not a scale. A file that asks for program 30 on
            # its drum channel (鳥の詩 does) has not asked for "the kit near 30",
            # and choosing one turned the kick into a marimba -- gm.sf2's 25 is
            # a TR-808 in name only. A synth keeps the default kit for a number
            # it does not know, so this plays the standard one.
            if percussion:
                preset = presets.get(program) or default
            else:
                preset = nearest_program(presets, program) or default
            prog_start.append(len(flat_slots) + 1)
            if preset is None:
                prog_sprite.append(-1)
                prog_count.append(0)
                continue
            sprite = sprites.index(preset["sprite"])
            prog_sprite.append(sprite)
            slots: list[int] = []
            for slot, _semis in preset["notes"]:
                if int(slot) >= 0 and int(slot) not in slots:
                    slots.append(int(slot))
            for slot in slots:
                flat_slots.append(slot)
                flat_roots.append(roots.get((sprite, slot), 0.0))
            prog_count.append(len(slots))
            for note in range(128):
                if preset is None:
                    voice.append(-1)
                    semis.append(0.0)
                    continue
                slot, semis_ = preset["notes"][note]
                voiced_on = sprite
                if int(slot) < 0 and default is not None and default is not preset:
                    # The preset cannot reach this key -- a bassoon's bottom
                    # octave, a kit's unused notes -- so the bank's own first
                    # preset answers instead of the note falling silent. An
                    # edition carries a few dozen programs; borrowing is what
                    # keeps the rest of a MIDI audible. `voiced_on` and not
                    # `sprite`: only this note is borrowed, and the next one of
                    # the same preset is back on the preset's own sprite.
                    slot, semis_ = default["notes"][note]
                    if int(slot) >= 0:
                        voiced_on = sprites.index(default["sprite"])
                if int(slot) < 0:
                    voice.append(-1)
                    semis.append(0.0)
                    continue
                voice.append(voiced_on * 100000 + int(slot))
                semis.append(round(float(semis_), 2))
    lines = ["// Generated by tools/sf2_bank.py -- do not edit.", ""]
    out.mkdir(parents=True, exist_ok=True)
    # A percussion page answers to CC0 = 120, not to the `1` its bank number
    # would split into: bank 128 is GM2's "the drum kits live here", and no file
    # ever asks for CC0 = 1 to reach it.
    page_msb = [120 if bank == PERCUSSION_BANK else bank // 128 for bank in banks]
    page_lsb = [0 if bank == PERCUSSION_BANK else bank % 128 for bank in banks]
    # The two 32,768-key tables are *run-length encoded*: `Bank.voice` is a
    # sample slot per key and the same slot repeats four keys at a time across a
    # preset, so 32,768 numbers compress to about 3,600 runs; `Bank.semis` is a
    # pitch correction that is 0 on most of the keyboard. Written out flat they
    # are 290 KB of a five-megabyte `project.json`; as runs they are 110, and the
    # loader pays a binary search per note it converts -- once per note of a
    # *pasted* file, not once per frame.
    tables = (
        ("Bank.progSprite", prog_sprite),
        ("Bank.progStart", prog_start),
        ("Bank.progCount", prog_count),
        ("Bank.slots", flat_slots),
        ("Bank.slotRoots", flat_roots),
        ("Bank.kitMap", kit_map),
        ("Bank.pageMsb", page_msb),
        ("Bank.pageLsb", page_lsb),
    )
    for name, values in tables:
        # A whole float is written as an integer: `Bank.semis` is a pitch
        # correction that is 0.0 on most of the 32,768 keys, and `0.0` costs
        # three bytes of `project.json` where `0` costs one. The VM reads either
        # as the same number, and this file is 4% of a project that has a 5 MB
        # ceiling.
        values = [int(v) if isinstance(v, float) and v.is_integer() else v for v in values]
        (out / f"{name}.jsa").write_text(
            json.dumps(values, separators=(",", ":")), encoding="utf-8")
        lines.append(f'import "{prefix}{name}.jsa";')
    for name, values in (("Bank.voice", voice), ("Bank.semis", semis)):
        at, length, vals = run_length(values)
        stem = "v" if name == "Bank.voice" else "s"
        for part, data in ((f"Bank.{stem}At", at), (f"Bank.{stem}Len", length),
                           (f"Bank.{stem}Val", vals)):
            (out / f"{part}.jsa").write_text(
                json.dumps(data, separators=(",", ":")), encoding="utf-8")
            lines.append(f'import "{prefix}{part}.jsa";')
    lines.append("")
    lines.append(f"public Song.bankBanks = {len(banks)};")
    lines.append(f"public Song.bankSprites = {len(sprites)};")
    # The index of the piano sprite, which the dispatcher uses as the `else` of
    # its clone chain and which songs are checked against.
    piano = sorted(report["sprites"]).index(PIANO_SPRITE) if PIANO_SPRITE in report["sprites"] else -1
    lines.append(f"public Song.pianoSprite = {piano};")
    return "\n".join(lines), {"entries": len(voice), "sprites": sprites}


def render_classes(sound_files: dict[str, list[dict]], voice: str | None = None,
                   prefix: str = "", voice_piano: str | None = None,
                   pool: str | None = None, piano_pool: str | None = None) -> str:
    """One class per sample sprite, each carrying the note's own script.

    `pool` / `piano_pool` are accepted and ignored: the voice pool they named is
    gone. It reused clones instead of making one per note, which is faster but
    audibly wrong -- Scratch's volume and pitch effects belong to the target, so
    a reused voice un-mutes and re-tunes the tail of the note before it. See
    userspace/np5/voice.inc.jsw.
    """
    del pool, piano_pool
    lines = ["// Generated by tools/sf2_bank.py -- do not edit.", ""]
    for sprite, sounds in sorted(sound_files.items()):
        cls = sprite.replace(".", "_")
        lines.append(f"class {cls} {{")
        for sound in sounds:
            lines.append(f'    import "{prefix}{sound["file"]}" as "{sound["name"]}";')
        lines.append(render_durations(sounds))
        lines.append(render_seconds(sounds))
        which = voice_piano if (sprite == PIANO_SPRITE and voice_piano) else voice
        if which:
            lines.append(f'    include "{which}"')
        lines.append("}")
        lines.append(f'{cls}: name="{sprite}", x=0, y=0, size=100, direction=90, show=0;')
        lines.append("")
    return "\n".join(lines)


def sound_seconds(sound: dict) -> float:
    rate = float(sound.get("rate") or 0)
    return round(sound.get("frames", 0) / rate, 3) if rate else 0.0


def render_durations(sounds: list[dict]) -> str:
    """``private VoiceDur = [...]`` -- how long each slot's audio actually lasts.

    A voice has to know this, because a note can be longer than its sample and
    Scratch cannot loop one: `Sound.playSound` on a target that is already
    playing restarts the file from the beginning (`SoundPlayer.play` builds a
    fresh source node), so replaying it is the only way to keep a long note
    sounding. A MIDI file is full of long notes -- in a real one 4-5% of the
    notes outlast 1.5 s, and the held ones are the ones a listener notices: a
    13 s seashore, a 35 s string pad, a 6 s sung note. Without this they simply
    stop, and the expression curve that shapes them is never heard at all.

    **0 is "never retrigger".** `retrigger` marks a slot that was *looped out*
    from a few milliseconds of attack and a 4 ms loop -- a fabricated sustain,
    where replaying the file continues the tone -- and that belongs to a
    sustaining instrument. A slot that is a real recording (a piano, a plucked
    string, a bell, a drum) is 0: replaying one of those is a re-strike, which is
    a different note, not a longer one.
    """
    entries = []
    for sound in sounds:
        entries.append(sound_seconds(sound) if sound.get("retrigger") else 0)
    return "    private VoiceDur = [" + ", ".join(str(x) for x in entries) + "];"


def render_seconds(sounds: list[dict]) -> str:
    """``private VoiceSecs = [...]`` -- how long *every* slot's audio lasts.

    `VoiceDur` says which slots may be replayed to continue a note; this says
    how long the file is, for the one kind of note that must not be cut short by
    the score: a drum. A MIDI writes a percussion hit as a note of a few ticks
    -- it is a key press, not a duration -- so ending the voice at the note's
    end chops the hit a tenth of the way through: a kick becomes a click, a
    crash becomes a closed hat, and a snare loses its body. That is heard as the
    *wrong drum*, which is what this table is for: a percussive voice waits for
    its own audio instead of for the note.
    """
    return ("    private VoiceSecs = ["
            + ", ".join(str(sound_seconds(sound)) for sound in sounds) + "];")


def summary(report: dict, out: Path) -> str:
    lines = [f"bank: {report['source']}", f"  presets: {len(report['presets'])}"]
    total = 0
    for sprite, info in report["sprites"].items():
        total += info["bytes"]
        lines.append(f"  {sprite:14s} {info['count']:4d} sounds  {info['bytes'] / 1e6:7.2f} MB")
    lines.append(f"  total {total / 1e6:.2f} MB in {out}")
    return "\n".join(lines)


# ------------------------------------------------------------------ inspect


def inspect(args) -> int:
    sf2 = Sf2(Path(args.sf2).expanduser())
    wanted = _select_presets(sf2, args.banks, args.programs, args.kits)
    used = {z.sample for p in wanted for z in p.zones if z.sample >= 0}
    looped = [sf2.samples[i] for i in used if sf2.samples[i].has_loop]
    tonal = [p for p in wanted if is_sustaining(p)]
    print(sf2.path)
    print(f"  presets {len(sf2.presets)}  samples {len(sf2.samples)}  selected {len(wanted)} ({len(tonal)} sustaining)")
    print(f"  samples reachable {len(used)}  with a loop {len(looped)}")
    if looped:
        secs = sorted(s.seconds for s in looped)
        loops = sorted((s.loop_end - s.loop_start) / s.rate for s in looped)
        print(f"  sample length  med {secs[len(secs) // 2]:.3f}s  max {secs[-1]:.3f}s")
        print(f"  loop length    med {loops[len(loops) // 2]:.4f}s  max {loops[-1]:.4f}s")
        per_second = 2 * looped[0].rate
        print(f"  baked at {args.sustain}s mono16 -> {len(looped) * int(args.sustain * per_second) / 1e6:.2f} MB over {len(looped)} sounds")
    banks: dict[int, int] = {}
    for preset in sf2.presets:
        banks[preset.bank] = banks.get(preset.bank, 0) + 1
    print(f"  banks {banks}")
    for preset in wanted[:6]:
        print(f"   {preset.bank:3d}:{preset.program:3d} {preset.name[:24]:24s} zones {len(preset.zones)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    ins = sub.add_parser("inspect", help="report what the SoundFont holds")
    ins.add_argument("sf2")
    ins.add_argument("--banks", default="0,128", help="comma separated bank numbers, or 'all'")
    ins.add_argument("--programs", default=None,
                     help="comma separated GM program numbers or ranges, e.g. 0-15,40,73")
    ins.add_argument("--kits", default=None,
                     help="which drum kits (bank 128 programs) to report when\n"
                          "--programs is given, or 'all'")
    ins.add_argument("--sustain", type=float, default=1.5)
    ins.set_defaults(func=inspect)

    bld = sub.add_parser("build", help="bake samples and write bank.json + synth.gm.jsw")
    bld.add_argument("sf2")
    bld.add_argument("-o", "--out", default="build/np5-bank")
    bld.add_argument("--banks", default="0,128")
    bld.add_argument("--kits", default=None,
                     help="which drum kits (bank 128 programs) to carry when\n"
                          "--programs is given: '0' is the standard kit, '0,16' adds\n"
                          "the power kit, 'all' every one the font has")
    bld.add_argument("--programs", default=None,
                     help="comma separated GM program numbers or ranges: an edition\n"
                          "that carries only the instruments it needs is the only way a\n"
                          "500 MB sound font fits in a project")
    bld.add_argument("--velocity", type=int, default=100, help="velocity used to pick a layer")
    bld.add_argument("--attenuation", action="store_true",
                     help="scale each sample by the font's own zone attenuation. Off by\n"
                          "default: the fonts here are already level-matched and their\n"
                          "zone levels are not a mix")
    bld.add_argument("--sustain", type=float, default=3.0, help="seconds for sustained instruments")
    bld.add_argument("--max-rss", type=float, default=1.5,
                     help="stop if the bake passes this many GB resident (default 1.5):\n"
                          "a font is read by seeking, so anything above it is a leak")
    bld.add_argument("--max-gap", type=float, default=12.0,
                     help="the widest a thinned instrument may stretch a sample, in\n"
                          "semitones: `--keys` is a floor, and samples are added back\n"
                          "when the kept ones would be further apart than this")
    bld.add_argument("--keys", type=int, default=0,
                     help="keep at most this many samples per instrument, spread across\n"
                          "the keys and pitch-corrected in between (0 = every zone). A\n"
                          "font that records one sample per key needs this to fit; a\n"
                          "drum kit is never thinned")
    bld.add_argument("--piano-from", default=None,
                     help="take program 0 from this font instead. A concert piano is\n"
                          "sampled once per key -- 128 samples -- which a GM font that\n"
                          "carries a hundred instruments cannot afford, so the piano\n"
                          "comes from a piano")
    bld.add_argument("--piano-program", type=int, default=0,
                     help="which program of `--piano-from` is the piano (default 0)")
    bld.add_argument("--piano-gain-db", type=float, default=0.0,
                     help="lift the piano taken by `--piano-from` by this many dB when\n"
                          "the samples are baked. A concert piano is recorded well under\n"
                          "a GM bank's instruments, and under a band it disappears; the\n"
                          "lift belongs here rather than in the mixer, so the dynamics\n"
                          "still have their headroom")
    bld.add_argument("--piano-keys", type=int, default=0,
                     help="thin the borrowed piano to at most this many samples (0 =\n"
                          "keep every zone, so every key is its own recording)")
    bld.add_argument("--drums-from", default=None,
                     help="take the drum kits (bank 128) from another sound font. A\n"
                          "kit that is a performance sliced per key still *looks* like a\n"
                          "GM kit in the zone table, so a font whose drum samples are\n"
                          "named -- 'Std Kick', 'Hi-Hat Closed' -- is what makes the\n"
                          "mapping checkable")
    bld.add_argument("--keep-whole", action="store_true",
                     help="keep a whole percussion sample. Off: a drum is cut at\n"
                          "the end of its first hit, because some fonts record a kit\n"
                          "loop and a slice holds two hits (heard as a second drum)")
    bld.add_argument("--keep-lead", action="store_true",
                     help="keep the silent frames at the head of a sample. A font with\n"
                          "20-30 ms of them there sounds like it plays late, so they are\n"
                          "skipped by default")
    bld.add_argument("--trim", type=float, default=0.0,
                     help="cut every baked sample to this many seconds, with a 15 ms fade\n"
                          "(0 = the sample's own length). A six-second piano tail costs\n"
                          "half a megabyte per sample for a decay nobody hears")
    bld.add_argument("--decay", type=float, default=1.0, help="seconds for plucked/percussive ones")
    bld.add_argument("--fx-fade", type=float, default=0.4,
                     help="fade-in seconds for the ambience programs (seashore, helicopter, applause)")
    bld.add_argument("--fx-gain", type=float, default=0.7,
                     help="linear level for those, as a fraction of full scale")
    bld.add_argument(
        "--prefix",
        default="",
        help="path prefix for sound imports, from the project file that includes the bank",
    )
    bld.add_argument(
        "--voice",
        default=None,
        help="file included inside every sample sprite (the note voice), relative to the bank",
    )
    bld.add_argument(
        "--voice-piano",
        default=None,
        help="file included inside the piano sprite instead of --voice",
    )

    bld.add_argument(
        "--piano", default=None, metavar="DIR",
        help="use Scratch's own piano multi-samples (the music extension's 1-piano folder)",
    )
    bld.set_defaults(func=build)

    pia = sub.add_parser("piano", help="re-bake only the piano of an existing bank")
    pia.add_argument("--bank", default="userspace/np5/bank", help="the baked bank directory")
    pia.add_argument("--keys", required=True,
                     help="a directory of 1.wav..128.wav, or an .sb3 with a per-key sprite")
    pia.add_argument("--base", type=int, default=0,
                     help="the MIDI note the sample named 1 is (default 0)")
    # 3.5 s, not 2: a piano sample is still -28 dB at 2.5 s, which is the
    # difference between a note that rings and one that stops. Measured on the
    # example's C4: -16 dB at 1 s, -28 at 2.5, -38 at 4.
    pia.add_argument("--trim", type=float, default=3.5, help="seconds kept from each sample")
    pia.add_argument("--mp3", type=int, default=96,
                     help="MP3 bitrate in kbit/s, 0 to keep WAV (default 96)")
    pia.add_argument("--prefix", default="", help="path prefix for sound imports")
    pia.add_argument("--voice", default=None, help="the note voice, relative to the bank")
    pia.add_argument("--voice-piano", default=None,
                     help="the clone body for the piano sprite, relative to the bank")

    pia.add_argument("--keep-source", action="store_true",
                     help="leave bank.json's source field alone")
    pia.set_defaults(func=piano)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
