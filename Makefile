PY ?= python3

.PHONY: help install uninstall test hello demo assets rules sample npdemo np5 np5-assets np5-debug np5-release np5-upload np5-size np5-bank np5-piano np5-song np5-voices np5-meta serve i386-boot i386-memz np5-font np5-credit np5-hex np5-probe np5-msbasic np5-lx5 np-scratch scratch-audit scratch-slim decompile roundtrip grammar vscode-data check vscode-ext nvim-syntax nvim-check anim3d anim3d-show anim3d-embed tmreal rv64 rv64-oracle rv64-disk rv64-bios rv64-timer rv64-font rv64-glyph rv64-cprobe rv64-smode rv64-opensbi rv64-opensbi-sb3 rv64-opensbi-boot pen-dot pen-map clean

# TurboWarp loads a build with
#   https://turbowarp.org/?project_url=http://localhost:8000/build/<x>/<x>.sb3
# and that fetch is cross-origin, so plain `python3 -m http.server` fails with no
# useful error. The root matters too: the i386 project loads tools/i386mem.js
# beside the .sb3.
serve:
	$(PY) tools/serve.py --port 8000

help:
	@echo "make install  - install the jswc command (./install.sh; needs no sudo)"
	@echo "make uninstall- remove that command and its private venv"
	@echo "make test     - run the unit test suite"
	@echo "make hello    - compile examples/hello.jsw to build/hello.sb3"
	@echo "make demo     - compile examples/demo.jsw to build/demo.sb3"
	@echo "make assets   - compile the asset-import demo"
	@echo "make rules    - compile the language-rules demo"
	@echo "make sample   - compile the 828-line reference file to build/sample.sb3"
	@echo "make npdemo   - compile the self-testing mini NotePlayer demo"
	@echo "make np5-bank - bake the GM2 sample bank NotePlayer V5 imports"
	@echo "make np5-piano- opt in to the 3D keyboard example's quieter piano"
	@echo "make np5-font - decode the rv64 console font into pen strokes"
	@echo "make np5-credit - report the credit costume (see tools/credit_image.py)"
	@echo "make np5      - build the NotePlayer V5 project (bank + song, lazy resources)"
	@echo "make np5-debug - the same project with the .jsa lists inline"
	@echo "make np5-release - the same project with every name renamed, for build/"
	@echo "make np5-upload  - np5-release as scratch.mit.edu takes it: minified + mp3"
	@echo "make np5-msbasic - the private edition: MS_Basic.sf2 behind NP5 (MS_PROGRAMS=…)"
	@echo "make np5-lx5     - the 2.9 GB LX5 font, six samples an instrument (LX5_KEYS=…)"
	@echo "make i386-obf - the i386 machine with names hidden (integers stay inline)"
	@echo "make i386-memz - stage the MEMZ sample disk again and rebuild"
	@echo "make i386-boot BOOT=sector.bin | DISK=disk.img - boot something else'
	@echo "make np5-size - project.json, split into song and code, against the 5 MB limit"
	@echo "make np5-song - load another MIDI: make np5-song SONG=x.mid"
	@echo "make np5-voices - re-assign the baked song's samples to the current bank"
	@echo "make np5-meta - re-read the baked song's title/size/lyrics from its own hex"
	@echo "make serve    - serve this directory on :8000 for TurboWarp's project_url"
	@echo "                (needs CORS: turbowarp.org fetches localhost cross-origin)"
	@echo "make np5-hex  - a MIDI as hex, to paste into the project's input box"
	@echo "make np5-probe- headless health check: tick rate, voices, clones"
	@echo "make np-scratch - the Scratch edition: lowered, slimmed, audited"
	@echo "make scratch-audit - say what would stop scratch.mit.edu taking a project"
	@echo "make scratch-slim  - convert the note player's sounds to mp3 (202 -> 12 MB)"
	@echo "make anim3d   - compile the pen-only 3D engine demo"
	@echo "make anim3d-show - regenerate the running order from wem_example"
	@echo "make anim3d-embed - refresh the copies spliced into the host projects"
	@echo "make decompile- sb3 -> jsw for the demos and the reference project"
	@echo "make roundtrip- decompile + recompile and run the equality tests"
	@echo "make grammar  - regenerate the VS Code TextMate grammar"
	@echo "make vscode-data - regenerate the completion database"
	@echo "make vscode-ext - link vscode-jsw/ into ~/.vscode/extensions"
	@echo "make nvim-syntax - regenerate the Neovim plugin in nvim/"
	@echo "make nvim-check - highlight a fixture with a real nvim"
	@echo "make tmreal   - tokenise the grammar with real TextMate (needs npm install)"
	@echo "make rv64     - build the RV64 machine with the ISA payload"
	@echo "make rv64-disk- build it with the block-device payload instead"
	@echo "make rv64-bios - build it with the BIOS payload instead"
	@echo "make rv64-timer- build it with the CLINT/trap payload instead"
	@echo "make rv64-cprobe - build the compressed-instruction probe"
	@echo "make rv64-smode   - build the privilege-boundary probe"
	@echo "make rv64-opensbi - boot QEMU's OpenSBI in the reference model"
	@echo "make rv64-opensbi-sb3 - wrap it for the Scratch machine"
	@echo "make rv64-opensbi-boot - POST, then boot the staged firmware"
	@echo "make rv64-glyph- build it with the one-letter alignment test"
	@echo "make rv64-font  - rebuild the CP437 glyph table"
	@echo "make pen-dot   - build the minimal pen measurement project"
	@echo "make pen-map   - build the dot-placement probe"
	@echo "make rv64-oracle - diff the Python reference against qemu-system-riscv64"
	@echo "make check    - parse + diagnose the reference file"
	@echo "make clean    - remove build artifacts"

test:
	$(PY) -m unittest discover -s tests -t . -v

hello:
	$(PY) -m jswc build examples/hello.jsw -o build/hello.sb3

demo:
	$(PY) -m jswc build examples/demo.jsw -o build/demo.sb3

assets:
	$(PY) -m jswc build examples/assets_demo.jsw -o build/assets_demo.sb3

rules:
	$(PY) -m jswc build examples/rules_demo.jsw -o build/rules_demo.sb3

sample:
	$(PY) -m jswc build sample.jsw -o build/sample.sb3 \
		--enable commentMetadata --allow-undefined

npdemo:
	$(PY) -m jswc build examples/npdemo.jsw -o build/npdemo.sb3

# NotePlayer V5's sample bank: one sprite per GM family, looped samples baked
# to a playable length (Scratch has no loop points), and the note -> sample
# table the compiler bakes into the event stream.
#
# The bank that ships is LX5 -- a 2.9 GB GM2 font recorded one sample per key --
# at its own density (every zone, `--keys 0`) and cut to 2 s (`--trim`). It is
# eighty times the size of the shareware `gm.sf2` this project started on and
# every instrument is the real one: a pizzicato has a pizzicato, not two samples
# twenty semitones apart. A Scratch project has to fetch and decode every sound
# before the first note, so this is also the one target whose size is worth
# watching: 114 MB of project (204 MB of bake). TurboWarp has no limit and
# scratch.mit.edu accepted the 89.8 MB version of it, but if an upload is
# refused, thin it with the knobs below rather than dropping instruments.
#
#   make np5-bank                                   # LX5, every zone: 204 MB
#: mp3 bitrate for `make np5-upload` (96k also fits, 128k is what
#: `make scratch-slim` uses for the np4 edition).
NP5_UPLOAD_BITRATE ?= 128k
#   make np5-bank BANK_MAX_GAP=6 BANK_TRIM=2.5      # thinned: 143 MB
#   make np5-bank BANK_MAX_GAP=12                   # looser still: 69 MB
#   make np5-bank BANK_SF2=~/…/gm.sf2 BANK_PROGRAMS=all BANK_KEYS=0 \
#                 BANK_TRIM=0                       # the old 3 MB font: 4 MB
#
# `--keys 0` means "every zone the font has", and for this font that is 23 per
# instrument, three to four semitones apart. That is the density that matters,
# and it is worth its size twice over:
#
#   * pitch. Six picks over a piano's 87 keys land 16-20 semitones apart, so a
#     note between two of them was played ten semitones off -- heard as the
#     wrong note. Every zone leaves nothing more than two apart.
#   * notes going missing. scratch-audio keeps one player per sound *per
#     sprite*, so a preset's zone count is also its polyphony: a six-zone piano
#     plays six notes. Measured on Counting Stars, 1360 of 15262 notes stopped
#     a different note that was still sounding at thirteen zones and *none* do
#     at twenty-three; on niao-zhi-shi.mid 15.8% -> 3.6%.
#
# `--max-gap 2` is the thinner's threshold, and at `--keys 0` it never fires.
# Raise it (with `BANK_TRIM` to taste) to trade quality back for size.
BANK_SF2 ?= $(HOME)/Downloads/LX5_GM2_Complete.sf2
BANK_KEYS ?= 0
BANK_TRIM ?= 2.0
# `--keys` only says how many samples to *start* with; `--max-gap` adds samples
# back until no note is further than that many semitones from one. At
# `BANK_KEYS=0` (every zone) the gap cap never fires, and lowering it is how a
# bank is thinned deliberately.
BANK_MAX_GAP ?= 2
BANK_KITS ?= $(KITS)
BANK_PROGRAMS ?= $(MS_PROGRAMS)
# The drum kits come from another font, on purpose. LX5 records a kit as a
# *performance* sliced one key at a time: every slice holds its own hit and the
# beginning of the next one, and nothing in the zone table says what drum a
# slice is -- so its kits cannot be checked, and they sounded like the wrong
# drums. `MS_Basic` names its samples ("Std Kick", "Std Snr 1", "Hi-Hat
# Closed", "Crsh 1"), so every key's drum is known and verifiable, and the
# melodic side keeps LX5's quality. `BANK_DRUMS_FROM=` (empty) bakes the kits
# from the main font again.
BANK_DRUMS_FROM ?= $(HOME)/Documents/MuseScore3/SoundFonts/MS_Basic.sf2
# The piano is recorded, not borrowed: `LX5_ConcertPiano_QRS` has one sample per
# key (128 of them, 24 MB baked), which the GM font cannot carry for every
# instrument. It replaces program 0 only -- a file that asks for Mellow Piano or
# Bright Piano still gets the GM font's -- and it lands on its own sprite
# (`synth.gm.p`) so it cannot bloat the chromatic percussion beside it.
# `BANK_PIANO=` (empty) bakes the GM font's own piano again.
BANK_PIANO ?= $(HOME)/Downloads/LX5_ConcertPiano_QRS.sf2
# dB the borrowed piano is lifted by when the samples are baked. The QRS
# concert piano is recorded well under a GM bank's instruments -- median
# peak -17.7 dBFS against the melodic families' -11.7 -- and under a band it
# is inaudible, so +6 dB brings it level with them. The lift is baked into the
# samples, not applied in the mixer, so loud chords are not clamped and the
# source .sf2 is never touched.
BANK_PIANO_GAIN ?= 6
#
# The piano used to be replaced here with the 3D keyboard example's 128 samples,
# one per MIDI note. That set is mastered much lower than the SoundFont's other
# instruments: the piano vanished under the mix, so the font's own piano is what
# ships now. `PIANO=` + the `np5-piano` target still exist for re-applying the
# example's set deliberately.
PIANO ?= userspace/MIDIPlayer_Example_3DKeyboard.sb3
# `--sustain 3`: a sustaining sample is looped out to three seconds, and that
# length is also how often the player re-articulates a longer note (the voice
# replays the file when it runs out -- Scratch cannot loop a sound). Three
# seconds covers every note in ordinary music; a second and a half covered
# almost none of the held ones, which went silent instead of growing.
# `--trim 2.5` is the ceiling the thinning buys: an LX5 sample is six seconds of
# tail nobody hears, and cutting it is a third of the project.
#
# A bank this size changes what "the bank" means for the other targets: after
# `make np5-bank`, `make np5-voices` re-points the baked song's slots at it --
# a song keeps the slot numbers of the bank it was baked against, and the slots
# of a different font are different samples.
np5-bank:
	@test -f "$(BANK_SF2)" || { echo "the sound font is not there: $(BANK_SF2)"; \
	  echo "point BANK_SF2= at one of:"; ls -1 $(HOME)/Documents/MuseScore3/SoundFonts/*.sf2 2>/dev/null | sed 's/^/  /'; exit 2; }
	$(PY) tools/sf2_bank.py build $(BANK_SF2) -o userspace/np5/bank \
	    --sustain 3 --voice ../voice.inc.jsw --prefix bank/ \
	    --programs "$(BANK_PROGRAMS)" --kits "$(BANK_KITS)" \
	    --keys $(BANK_KEYS) --trim $(BANK_TRIM) --max-gap $(BANK_MAX_GAP) \
	    $(if $(BANK_PIANO),--piano-from "$(BANK_PIANO)",) \
	    $(if $(BANK_PIANO),--piano-gain-db $(BANK_PIANO_GAIN),) \
	    $(if $(BANK_DRUMS_FROM),--drums-from "$(BANK_DRUMS_FROM)",)
# The scratch piano was too quiet next to the font's instruments; keep the
# font's own program 0..7. Run `make np5-piano` only to put it back on purpose:
# it swaps 10 slots of `synth.gm.a` for a `synth.piano` sprite, and a song baked
# afterwards is voiced against whichever bank was in place at the time -- so
# `make np5-voices` has to follow it either way.
#
# A copy of the bank and the song from before this switch (the scratch piano) is
# in build/backups/, which is ignored by git:
#
#   cp -R build/backups/bank-scratch-piano/. userspace/np5/bank/
#   cp -R build/backups/song-scratch-piano/. userspace/np5/song/
#
#	$(PY) tools/sf2_bank.py piano --bank userspace/np5/bank --keys $(PIANO) \
#	    --voice ../voice.inc.jsw --prefix bank/

# Only the piano. The other 449 samples came from a SoundFont that may not still
# be on the machine; this needs nothing but the piano samples themselves.
np5-piano:
	$(PY) tools/sf2_bank.py piano --bank userspace/np5/bank --keys $(PIANO) \
	    --voice ../voice.inc.jsw --prefix bank/

# The HUD's font: the same CP437 bitmap the rv64 console draws with, decoded
# into horizontal runs so a glyph is thirteen pen strokes, not 120 bit tests.
np5-font:
	$(PY) tools/font_runs.py userspace/rv64/assets/lists/font.jsa -o userspace/np5/assets/lists

# The credit line in the corner of the playing screen, drawn from the baked face
# into a costume: ninety characters of pen text is seven thousand strokes a
# frame, three times the whole 3D scene, and a sprite costs the renderer nothing.
# Re-run it whenever the credit's text or the face's tables change.
np5-credit:
	$(PY) tools/credit_image.py

# The player itself. It needs bank/synth.gm.jsw and song/song.jsw, both
# generated: the first by np5-bank, the second by np5-song.
# The resource costumes are generated from the `.jsa` lists, so the debug
# build has the same plan the release reads from. `resources.jsw` and
# `assets/resources` are checked in; this keeps them in step after a song bake.
np5-assets:
	$(PY) tools/np5_resources.py generate

np5: np5-assets
	$(PY) tools/np5_resources.py release-src --out build/np5-release-src
	$(PY) -m jswc build $(NP5_LAZY_SRC) -o build/np5.sb3

# The direct-import source: every `.jsa` list is in project.json, so it opens
# instantly and the resource sprite returns at once. The tests build from this
# source; `make np5` is the lazy project a reader should open.
np5-debug: np5-assets
	$(PY) -m jswc build userspace/np5/main.jsw -o build/np5-debug.sb3

# The special edition: the same player with a real sound font behind it. A
# Scratch project decodes every sound before the first note, so a font this size
# cannot be carried whole -- `MS_PROGRAMS` is the instruments it keeps. The list
# below is a quality core (piano, e-piano, harpsichord, celesta, vibes, organ,
# guitars, basses, solo strings, harp, strings, choir, brass, saxes, oboe,
# clarinet, piccolo, flute, recorder, ocarina, square lead, sitar, seashore)
# plus the standard drum kit, which `sf2_bank.py` always takes from bank 128.
#
#   make np5-msbasic                 # ~110 MB project, ~35 s to bake
#   make np5-msbasic MS_PROGRAMS=all # everything: ~350 MB, minutes to bake
#   make np5-msbasic MS_PROGRAMS=0   # the piano and the kit: ~34 MB
#
# The sources are copied into `build/np5_msbasic/src` and compiled there, so
# this never touches the public project and never forks the player: there is one
# `userspace/np5`, and an edition is that tree with another bank.
# Which drum kits to carry. A GM file picks a kit with a program change on the
# drum channel (Counting Stars asks for 24, aLIEz for 16) or with CC32 when it is
# a GM2 file (鳥の詩 asks for 30, which no font has: an unknown kit number now
# plays the *standard* kit, because kit numbers are names and the nearest one is
# a different drum -- gm.sf2's 25 is an TR-808, so 30 used to make the kick a
# 808). These nine are the whole GM/GS kit set, in the layout every sound font
# keeps them in; `KITS=all` also carries a font's own variants (MS_Basic has 37,
# Standard 1-7 and Room 1-7 and Jazz 1-4 among them).
KITS ?= 0,8,16,24,25,32,40,48,56
MS_SF2 ?= $(HOME)/Documents/MuseScore3/SoundFonts/MS_Basic.sf2
# The list is the instruments a General MIDI file actually reaches for, not all
# 128: the two it leaves out cost more than everything else together (`1` Bright
# Piano is 27 MB, `89` Warm Pad 12 MB). Any program the bank does not carry
# borrows one from *its own family* -- a marimba played by a vibraphone is a
# mallet, played by the bank's first preset it is a piano -- and only a family
# with nothing left in it falls back to the first preset.
MS_PROGRAMS ?= 0,4,6,8,9,11,12,13,18,19,24,25,27,32,33,34,38,40,41,42,46,47,48,50,52,53,56,57,60,61,65,66,68,70,71,72,73,74,79,80,81,99,104,120,122,127
np5-msbasic:
	@test -f "$(MS_SF2)" || { echo "the sound font is not there: $(MS_SF2)"; \
	  echo "point MS_SF2= at a .sf2 file"; exit 2; }
	$(PY) tools/np5_edition.py build build/np5_msbasic --sf2 "$(MS_SF2)" \
	    --programs "$(MS_PROGRAMS)" --kits "$(KITS)" \
	    $(if $(BANK_DRUMS_FROM),--drums-from "$(BANK_DRUMS_FROM)",)

# The same font and the same density as the default bank, built as its own
# project so the two can be compared side by side.
#
#   make np5-lx5 LX5_KEYS=6             # six picks, thinned: ~70 MB
#   make np5-lx5                        # every zone: ~110 MB
#   make np5-lx5 LX5_TRIM=0             # every zone, full length: 536 MB
LX5_SF2 ?= $(HOME)/Downloads/LX5_GM2_Complete.sf2
LX5_KEYS ?= 0
LX5_TRIM ?= 2.0
np5-lx5:
	@test -f "$(LX5_SF2)" || { echo "the sound font is not there: $(LX5_SF2)"; \
	  echo "point LX5_SF2= at a .sf2 file"; exit 2; }
	$(PY) tools/np5_edition.py build build/np5_lx5 --sf2 "$(LX5_SF2)" \
	    --programs "$(MS_PROGRAMS)" --kits "$(KITS)" --keys $(LX5_KEYS) \
	    --max-gap $(BANK_MAX_GAP) --trim $(LX5_TRIM) \
	    $(if $(BANK_PIANO),--piano-from "$(BANK_PIANO)",) \
	    $(if $(BANK_PIANO),--piano-gain-db $(BANK_PIANO_GAIN),) \
	    $(if $(BANK_DRUMS_FROM),--drums-from "$(BANK_DRUMS_FROM)",)

# The same project with every sprite, variable and custom block renamed. A plain
# `np5` build is what you can read in the editor and click through in the
# debugger, so this is a separate target rather than a default.
# Names only: `doObfuscation` adds the decoys, the string pools, the integer
# constants and the state machines, and on this project that is what pushed
# project.json past what scratch.mit.edu accepts to save ("PayloadTooLarge").
# `hideObjectNames` is the rename half -- no junk blocks, no pools -- so the
# upload stays as small as the source allows.
# `--minify` is on: it is what makes the difference between 5.8 MB of
# `project.json` and 4.2 MB, and everything it drops is a default the VM reads as
# absent -- the ids get shorter, nothing changes at run time. `--minify-require`
# is the guard: a build that grows past Scratch's 5 MB (or an asset past 10 MB)
# fails here instead of failing at the upload page. `NP5_RELEASE_MINIFY=0` for a
# release-shaped build you want to read ids in.
NP5_RELEASE_MINIFY ?= --minify --minify-require
# The release source has the `.jsa` imports removed and `Load.resLazy` 1: the
# lists start empty and the reader fills them from the costumes at the first
# green flag. The debug source keeps the imports and never pays the scan.
NP5_LAZY_SRC = build/np5-release-src/main.jsw
np5-release: np5-assets
	$(PY) tools/np5_resources.py release-src --out build/np5-release-src
	$(PY) -m jswc build $(NP5_LAZY_SRC) -o build/np5-release.sb3 \
	    --enable hideObjectNames $(NP5_RELEASE_MINIFY)

# Where the bytes are, against the two limits: `project.json` split into the
# song's lists and the code, per sprite, with the largest opcodes beside it.
# A feature is judged by which column it moves.
np5-size:
	$(PY) tools/size_report.py build/np5.sb3 build/np5-release.sb3 build/np5-upload.sb3

# What scratch.mit.edu will actually take: 50 MB a project and 5 MB of
# project.json. The release build is neither -- the bank is 130 MB of WAV and
# the JSON is 5.7 MB -- so this target does the two things that do not change
# what the project is: `--minify` (project.json 5.7 -> about 4.1 MB, short ids,
# nothing else) and mp3 (the same samples, 5.8x smaller, but lossy and a few
# milliseconds of encoder delay on each attack). `np5-release` stays the
# artifact to open in the editor; this one exists only to be uploaded.
np5-upload: np5-assets
	$(PY) tools/np5_resources.py release-src --out build/np5-release-src
	$(PY) -m jswc build $(NP5_LAZY_SRC) -o build/np5-upload.raw.sb3 \
	    --enable hideObjectNames --minify
	$(PY) tools/scratch_slim.py build/np5-upload.raw.sb3 \
	    -o build/np5-upload.sb3 --bitrate $(NP5_UPLOAD_BITRATE)
	@rm -f build/np5-upload.raw.sb3
	$(PY) tools/scratch_audit.py build/np5-upload.sb3 ${AUDIT_VM}

# Load a song: `make np5-song SONG=~/Downloads/x.mid`. Ticks are 1/16 beat, so
# the conversion bakes every tempo, program and bend into the event stream and
# the runtime only walks it.
SONG ?=
# track: the example's own colour source. A single-track MIDI exports (format
# 0) then give every note one hue, which is why `auto` and `channel` exist.
HUE ?= channel
# A black MIDI asks for thousands of simultaneous voices. THIN caps the note-ons
# in one tick and VOICES caps how many may sound at once; the notes that are
# held are kept first, because those are what the piece sounds like.
THIN ?= 0
VOICES ?= 0
np5-song:
	@test -n "$(SONG)" || { echo "usage: make np5-song SONG=path/to/song.mid [HUE=…] [THIN=N] [VOICES=N]"; exit 2; }
	$(PY) tools/midi_to_fl2.py convert "$(SONG)" -o userspace/np5/song \
	    --bank userspace/np5/bank/bank.json --prefix song/ --hue $(HUE) \
	    --thin $(THIN) --voices $(VOICES)
	$(PY) -m jswc build userspace/np5/main.jsw -o build/np5.sb3

# Re-voice the baked song. The converter assigns each note a sample slot so that
# two notes sounding together never share one (scratch-audio has a single player
# per sound per sprite, so a shared slot means the second note cuts the first).
# A song baked before that existed, or baked against an older bank, only needs
# this -- the notes themselves do not change.
np5-voices:
	$(PY) tools/midi_to_fl2.py reallocate userspace/np5/song \
	    --bank userspace/np5/bank/bank.json

# Refresh what the debug block says about the baked song: its name, its size and
# its lyrics. None of it can be recovered from the note lists, and a published
# project cannot read a file -- so a song baked before the block existed is
# brought up to date from the copy of the MIDI it already carries (`Song.hex`,
# written by np5-hex) rather than from a file nobody has any more.
np5-meta:
	$(PY) tools/midi_to_fl2.py meta --hex userspace/np5/song/builtin.jsw \
	    -o userspace/np5/song --prefix song/
	$(PY) -m jswc build userspace/np5/main.jsw -o build/np5.sb3

# The project asks for a song every time it starts: paste the contents of this
# file into the box, or press Enter to play the built-in one. Hex and not Base64
# because Scratch compares a string to a string by trying numbers first and then
# lowercasing, so "0" equals " " and "A" equals "a".
np5-hex:
	@test -n "$(SONG)" || { echo "usage: make np5-hex SONG=path/to/song.mid"; exit 2; }
	@mkdir -p build
	$(PY) tools/midi_to_hex.py "$(SONG)" -o build/song.hex
	-which pbcopy >/dev/null 2>&1 && pbcopy < build/song.hex && echo "  copied to the clipboard"

# Script-side health check: is the clock keeping time, does every clone retire?
# Audio is absent, so this is not a listening test -- it cannot hear a wrong
# pitch, only a stopped clock or a clone that never dies.
np5-probe:
	node tools/np5_probe.js build/np5.sb3 $${SECONDS:-5} $${FPS:-60}

# Can scratch.mit.edu take this project, and if not, what stops it? The audit
# reads the opcode list out of the VM, so it knows what vanilla Scratch runs.
scratch-audit:
	$(PY) tools/scratch_audit.py build/npdemo.sb3 --vm scratch-vm-develop

# The Scratch edition of the note player: D3, the pseudocode pane, the console
# and named timers are lowered or left out by `--target scratch`, and the
# samples become mp3 on the way out. One source, two builds.
np-scratch:
	$(PY) -m jswc build userspace/wem_np4_26b5/wem_np4_26b5.jsw \
	    -o build/wem_np4_26b5.scratch.sb3 --target scratch
	$(PY) tools/scratch_slim.py build/wem_np4_26b5.scratch.sb3 \
	    -o build/wem_np4_26b5.scratch.slim.sb3 --bitrate 128k
	$(PY) tools/scratch_audit.py build/wem_np4_26b5.scratch.slim.sb3 ${AUDIT_VM}

# ... and the one blocker that is only a file format: sounds as mp3. Scratch
# takes 50 MB a project and 10 MB a sound; the note player is 202 MB of WAV.
scratch-slim:
	$(PY) tools/scratch_slim.py userspace/wem_np4_26b5/wem_np4_26b5.sb3 \
	    -o build/wem_np4_26b5.slim.sb3 --bitrate 128k

anim3d:
	$(PY) -m jswc build anim3d/core.jsw -o build/preview/anim3d.sb3

anim3d-show:
	$(PY) tools/gen_anim3d_show.py

anim3d-embed:
	$(PY) tools/gen_anim3d_show.py
	$(PY) tools/embed_anim3d.py examples/anim3d_host.jsw
	$(PY) tools/embed_anim3d.py userspace/wem_np4_26b5/wem_np4_26b5.jsw
	$(PY) -m jswc build examples/anim3d_host.jsw -o build/preview/anim3d_host.sb3

rv64:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld start.S -o payload.elf
	$(PY) tools/gen_rv64_image.py userspace/rv64/payload.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/rv64/rv64.sb3

# the disk payload reads through the block window, so it needs the WebSocket
# server running: python3 tools/rv64_disk.py userspace/rv64/disk.img 65433
rv64-disk:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld disk.S -o disk.elf
	$(PY) tools/gen_rv64_image.py userspace/rv64/disk.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/rv64/rv64.sb3

# the BIOS: power-on self test on the 80x30 text plane, then halt
rv64-bios:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld bios.S -o bios.elf
	$(PY) tools/gen_rv64_image.py userspace/rv64/bios.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/rv64/rv64.sb3

# the whole interrupt path: CLINT -> MTIP -> trap -> handler -> mret
rv64-timer:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld timer.S -o timer.elf
	$(PY) tools/gen_rv64_image.py userspace/rv64/timer.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/rv64/rv64.sb3

# the CP437 glyph table: ASCII kept, box drawing and arrows generated
rv64-font:
	$(PY) tools/gen_rv64_font.py

# the privilege boundary: mret into S-mode, an SBI ecall, a delegated trap
rv64-smode:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld smode.S -o smode.elf
	$(PY) tools/gen_boot_image.py --payload userspace/rv64/smode.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/probe/smode.sb3
	$(PY) tools/gen_rv64_image.py userspace/rv64/bios.elf

# ---- i386: the 80386 line -------------------------------------------------
# What the staged disk holds. A whole raw disk image fits: sector 0 is the boot
# sector and the sectors after it are whatever it reads back with int 13h. The
# sample that ships is MEMZ -- its bootkit in sector 0, the cat in sectors 1-4,
# 128 sectors of room -- so the machine boots the animation on every start.
# `make i386-boot DISK=x.img` stages anything else.
MEMZ ?= userspace/i386/memz.img

# The firmware and a boot sector are flat binaries out of nasm; the image
# composer puts the ROM at 0xF0000 and a staged disk at 0x30000.
i386:
	cd userspace/i386 && nasm -f bin bios.asm -o bios.bin -l bios.lst
	cd userspace/i386 && nasm -f bin mbr.asm -o mbr.bin -l mbr.lst
	cd userspace/i386 && nasm -f bin meow.asm -o meow.bin -l meow.lst
	cd userspace/i386 && nasm -f bin ea32.asm -o ea32.bin -l ea32.lst
	cd userspace/i386 && nasm -f bin apiprobe.asm -o apiprobe.bin -l apiprobe.lst
	cd userspace/i386 && nasm -f bin mode13.asm -o mode13.bin -l mode13.lst
	cd userspace/i386 && nasm -f bin mode4.asm -o mode4.bin -l mode4.lst
	cd userspace/i386 && nasm -f bin dlprobe.asm -o dlprobe.bin -l dlprobe.lst
	cd userspace/i386 && nasm -f bin biosprobe.asm -o biosprobe.bin -l biosprobe.lst
	cd userspace/i386 && nasm -f bin waitprobe.asm -o waitprobe.bin -l waitprobe.lst
	$(PY) tools/i386_tones.py
	# the disassembler's tables: one asset and one list of names, both out of
	# tools/i386_dis.py so the two decoders cannot drift apart
	$(PY) tools/i386_dis.py --emit userspace/i386/assets/lists/dis.jsa
	$(PY) tools/i386_image.py --disk $(MEMZ) --check
	@echo "  -> disk.jsa holds $(MEMZ) (128 sectors, sector 0 = 0xAA55)"
	mkdir -p build/i386/tftp
	cp userspace/i386/meow.bin build/i386/tftp/boot.nbp
	$(PY) -m jswc build userspace/i386/i386.jsw -o build/i386/i386.sb3 --target turbowarp

# Every demo program the test-suite steps through. `i386` builds the firmware and
# the boot sectors; these are the small programs the CPU tests run in both
# machines, and a clone that only ran `i386` had sixty tests saying "assemble me
# first".
i386-extras:
	cd userspace/i386 && nasm -f bin pm16.asm -o pm16.bin -l pm16.lst
	cd userspace/i386 && nasm -f bin kernel.asm -o kernel.bin -l kernel.lst
	cd userspace/i386 && nasm -f bin sertest.asm -o sertest.bin -l sertest.lst
	cd userspace/i386 && nasm -f bin hw686.asm -o hw686.bin -l hw686.lst
	cd userspace/i386 && nasm -f bin linuxboot.asm -o linuxboot.bin -l linuxboot.lst
	cd userspace/i386 && nasm -f bin kstub32.asm -o kstub32.bin -l kstub32.lst
	cd userspace/i386 && nasm -f bin linuxdisk.asm -o linuxdisk.bin -l linuxdisk.lst
	cd userspace/i386 && nasm -f bin linuxdisk2.asm -o linuxdisk2.bin -l linuxdisk2.lst
	cd userspace/i386 && nasm -f bin fputest.asm -o fputest.bin -l fputest.lst
	cd userspace/i386 && nasm -f bin linuxinit.asm -o linuxinit.bin -l linuxinit.lst

# The kernel a real boot is measured on: Debian's 686 build. It is fetched
# because it is fifty megabytes, and decompressed on the host because the guest
# doing it itself would spend a day of emulated time before Linux printed a
# character. What comes out is the ELF a bootloader would have produced.
DEB_KERNEL ?= https://deb.debian.org/debian/pool/main/l/linux-signed-i386/linux-image-6.1.0-50-686_6.1.176-1_i386.deb

i386-vmlinux:
	mkdir -p build/i386
	@test -f build/i386/linux-image.deb || curl -fsSL -o build/i386/linux-image.deb $(DEB_KERNEL)
	$(PY) tools/mkvmlinux.py build/i386/linux-image.deb -o build/i386/vmlinux.elf
	@echo "now: python3 tools/linux_boot.py build/i386/vmlinux.elf 400000"

# GRUB, with a kernel inside it, in an image this machine's BIOS can boot: the
# menu, the keyboard and the twenty-seven megabytes of nothing a rescue floppy
# spends on modules are all the same, and now `/boot/vmlinuz` is on the volume.
i386-linuxiso: i386-extras
	mkdir -p build/i386
	@test -f build/i386/linux-image.deb || curl -fsSL -o build/i386/linux-image.deb $(DEB_KERNEL)
	$(PY) tools/mklinuxiso.py build/i386/linux-image.deb -o build/i386/linux.iso
	@echo "now: $(PY) tools/i386_disk.py build/i386/linux.iso"

# The network, in two processes: the wire the machine dials, and (for a real
# LAN address) the same wire attached to a physical interface as root.
i386-net:
	$(PY) tools/i386_net.py

IFACE ?= en10
i386-net-bridge:
	sudo $(PY) tools/i386_net.py --mode bridge --iface $(IFACE)

# iPXE is GPL and 400 KiB: it is fetched, not vendored, and only the TFTP
# directory needs it.
ipxe:
	mkdir -p build/i386/tftp
	curl -fsSL https://boot.ipxe.org/ipxe.pxe -o build/i386/tftp/ipxe.pxe
	@ls -l build/i386/tftp/ipxe.pxe

# One source, two builds. This one is what could be published to scratch.mit.edu:
# built-ins only, no extension that TurboWarp would allow.
# Boot a sector that was written elsewhere. `i386` rebuilds the disk from the
# repository's own mbr.bin, so this stages the sector *after* that and rebuilds:
#   make i386-boot BOOT=~/Downloads/nyan.bin
# then reload the TurboWarp page and click the flag.
# The hidden build of the machine. `--obf-ints none` is not cosmetic: hiding an
# integer costs a reporter at every use, and measured on this project that is
# 1.44x with the default form (one variable per constant) and 3.3x with the list
# form, against 1.0x for leaving the numbers inline. Names, decoys, split string
# pools and state machines are free by comparison. A CPU is literal-heavy and
# the point of it is speed, so it keeps the integers and hides everything else.
# `i386` (plain) and this build are frame-exact against each other for 120
# deterministic steps.
i386-obf:
	$(PY) -m jswc build userspace/i386/i386.jsw -o build/i386/i386-obf.sb3 \
	    --target turbowarp --enable doObfuscation --obf-ints none

# Stage the sample again after staging something else.
i386-memz:
	$(PY) tools/i386_image.py --disk $(MEMZ)
	$(PY) -m jswc build userspace/i386/i386.jsw -o build/i386/i386.sb3 --target turbowarp
	@echo "  -> build/i386/i386.sb3 boots $(MEMZ)"

i386-boot:
	@test -n "$(BOOT)$(DISK)" || { echo "usage: make i386-boot BOOT=sector.bin | DISK=disk.img"; exit 2; }
	$(PY) tools/i386_image.py $(if $(DISK),--disk "$(DISK)",--boot "$(BOOT)")
	$(PY) -m jswc build userspace/i386/i386.jsw -o build/i386/i386.sb3 --target turbowarp
	@echo "  -> build/i386/i386.sb3 boots $(if $(DISK),$(DISK),$(BOOT))"

i386-scratch: i386
	$(PY) -m jswc build userspace/i386/i386.jsw -o build/i386/i386-scratch.sb3 --target scratch

# the Scratch machine against the model, instruction for instruction
i386-check:
	$(PY) tools/i386_jsw_check.py --steps 30000

# the 386's protected mode, proved on the smallest program that needs it: a
# GDT, a far jump and a store through a descriptor whose base is not its
# selector. Both machines run the same bytes.
i386-pm:
	cd userspace/i386 && nasm -f bin pm16.asm -o pm16.bin
	$(PY) tools/i386_jsw_check.py --code userspace/i386/pm16.bin --steps 40 --no-build

# the smallest thing that deserves the name "kernel": protected mode, a page
# directory and a page table, CR0.PG, and six characters stored through them.
i386-kernel:
	cd userspace/i386 && nasm -f bin kernel.asm -o kernel.bin
	$(PY) tools/i386_jsw_check.py --code userspace/i386/kernel.bin --steps 6000 --no-build

# the same comparison into the setup utility: Delete stops the countdown and
# opens the setup straight away
i386-setup-check:
	$(PY) tools/i386_jsw_check.py --keys 0x53 --steps 900000 --no-build

# and through the boot menu: M stops the countdown, Down twice reaches "Reboot"
i386-menu-check:
	$(PY) tools/i386_jsw_check.py --keys 0x32,0x50,0x50 --steps 900000 --no-build

# paging, end to end: M-mode builds a table and turns satp on, S-mode reads the
# same word under two names and then faults on purpose into stvec
rv64-sv39:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld sv39.S -o sv39.elf
	$(PY) tools/gen_boot_image.py --payload userspace/rv64/sv39.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/probe/sv39.sb3
	$(PY) tools/gen_rv64_image.py userspace/rv64/bios.elf

# one letter only: the pixel-alignment test for the text plane
rv64-glyph:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld glyph.S -o glyph.elf
	$(PY) tools/gen_rv64_image.py userspace/rv64/glyph.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/rv64/rv64.sb3

# the compressed-instruction payload: run the C extension on the real machine.
# The BIOS image is put back afterwards so the tree stays bootable.
rv64-cprobe:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld cprobe.S -o cprobe.elf
	$(PY) tools/gen_boot_image.py --payload userspace/rv64/cprobe.elf
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/probe/cprobe.sb3
	$(PY) tools/gen_rv64_image.py userspace/rv64/bios.elf

# boot QEMU's OpenSBI blob in the reference model and report where it stops
rv64-opensbi:
	$(PY) tools/rv64_opensbi.py

# post, then hand off to the staged firmware the way a board does:
# make rv64-opensbi-boot -> build/probe/opensbi-boot.sb3
rv64-opensbi-boot:
	cd userspace/rv64 && zig cc -target riscv64-freestanding -nostdlib -static \
		-Wl,-T,link.ld bios.S -o bios.elf
	$(PY) tools/gen_boot_image.py
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/probe/opensbi-boot.sb3
	$(PY) tools/gen_rv64_image.py userspace/rv64/bios.elf

# the same firmware, wrapped for the Scratch machine: make rv64-opensbi-sb3
rv64-opensbi-sb3:
	$(PY) tools/gen_opensbi_image.py
	$(PY) -m jswc build userspace/rv64/rv64.jsw -o build/probe/opensbi.sb3
	$(PY) tools/gen_rv64_image.py userspace/rv64/bios.elf

# where a pen dot lands: integer vs half-integer coordinates
pen-map:
	$(PY) -m jswc build examples/pen_map.jsw -o build/pen_map.sb3

# the smallest pen test: four dots ten units apart and one letter
pen-dot:
	$(PY) -m jswc build examples/pen_dot.jsw -o build/pen_dot.sb3

rv64-oracle: rv64
	qemu-system-riscv64 -machine virt -cpu rv64 -bios none \
		-kernel userspace/rv64/payload.elf -serial file:/tmp/qemu_rv64.txt \
		-display none -no-reboot
	$(PY) tools/rv64_ref.py userspace/rv64/payload.elf

decompile: demo assets rules
	$(PY) -m jswc decompile build/demo.sb3 -o build/decompiled/demo.jsw
	$(PY) -m jswc decompile build/rules_demo.sb3 -o build/decompiled/rules_demo.jsw
	$(PY) -m jswc decompile sample_np4.26_sb3/project.json -o build/decompiled/sample.jsw

roundtrip: decompile test

grammar:
	$(PY) tools/gen_tm_grammar.py

vscode-data:
	$(PY) tools/gen_vscode_data.py

nvim-syntax:
	$(PY) tools/gen_vim_syntax.py

nvim-check:
	nvim --headless -u NONE -N -S tools/check_nvim_syntax.vim

tmreal:
	@node tools/check_grammar_real.js $(ARGS)

vscode-ext:
	@dest="$$HOME/.vscode/extensions/jaden-script"; \
	mkdir -p "$$HOME/.vscode/extensions"; \
	rm -rf "$$dest"; \
	ln -s "$(CURDIR)/vscode-jsw" "$$dest"; \
	echo "linked $$dest -> $(CURDIR)/vscode-jsw"; \
	echo "reload VS Code (Cmd+Shift+P -> Developer: Reload Window) to pick it up"

check:
	$(PY) -m jswc check sample.jsw

# The command, not the checkout: `./install.sh --check` says what it would do.
# A private venv keeps PEP 668 ("externally managed") out of the way, and the
# editable install means an edit under jswc/ is live on the next run.
install:
	./install.sh

uninstall:
	./install.sh --uninstall

clean:
	rm -rf build __pycache__ jswc/__pycache__ tests/__pycache__
