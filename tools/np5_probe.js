#!/usr/bin/env node
// Health probe for the NotePlayer V5 project: tick rate, live voices, clones.
//
//   node tools/np5_probe.js build/np5.sb3 5
//
// Audio is absent -- this only says whether the script side keeps time and
// whether every clone retires. Two things it deliberately does not do:
//
//   * it does not fake the clock. `Sequencer.WORK_TIME` and `WARP_TIME` are
//     `Date.now()` based, so a frozen clock turns any spin into a permanent
//     hang and the probe measures nothing. Real time in, real time out.
//   * it does not fetch extensions. `lmsTempVars2` (the thread variables the
//     voice uses) is stubbed with the same three opcodes, registered as a
//     builtin before the project loads.
//
// What to look for: `ticks/s` matches the song's tempo (a tick is 1/16 beat, so
// 100 BPM is 26.7), and `voices` equals `clones` and comes back down -- a
// monotonic climb means notes are never released.
//
//   node tools/np5_probe.js build/np5.sb3 5 30      # as scratch.mit.edu runs it
//   node tools/np5_probe.js build/np5.sb3 5 30 --json
//   node tools/np5_probe.js build/np5.sb3 5 30 --answer song.hex
//
// The player opens on its menu and waits there, so a headless run has to get past
// it: `Home.open` is held at 0 for the whole run -- the way "Start Playing" closes
// it -- unless `--home` asks for the menu itself, which is how the tests for the
// menu drive it. The paste box is opened by "Load MIDI" now, not by the green
// flag, so `--answer` only matters to a run that presses it (and `np5_load.js`
// asks the loader directly, which is what the menu button does).
//
// What a frame *costs* is `strokes` apart -- a pen layer has no partial update,
// so a screen is worth the strokes its whole picture takes. The summary carries
// `frames` (repaints since the green flag, `Piano.paints`) and `strokesPerFrame`;
// `--stroke-hist` prints where they landed, as a heat map, which is how "this
// screen is slow" becomes "these nine rows of text are the frame".
//
// The state is read through the Stage's *names*, so this needs a build without
// `doObfuscation`: an obfuscated project has no `Tick.tick` to find, and the
// probe says so rather than printing `undefined`.

process.env.LOG_LEVEL = "error";

const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..");

// `Runtime._step` asks the page whether the tab is hidden before it draws, so a
// headless run needs that much of a DOM.
global.document = { hidden: false };
const VirtualMachine = require(path.join(ROOT, "scratch-vm-develop", "src", "index.js"));

class TempVariablesStub {
    getInfo () {
        return {
            id: "lmsTempVars2",
            name: "Temp",
            blocks: [
                { opcode: "setThreadVariable", blockType: "command", arguments: { VAR: {}, STRING: {} } },
                { opcode: "getThreadVariable", blockType: "reporter", arguments: { VAR: {} } },
                { opcode: "changeThreadVariable", blockType: "command", arguments: { VAR: {}, NUM: {} } }
            ]
        };
    }

    setThreadVariable (args, util) {
        if (util.thread.tempVars === undefined) util.thread.tempVars = {};
        util.thread.tempVars[args.VAR] = args.STRING;
    }

    getThreadVariable (args, util) {
        return util.thread.tempVars === undefined ? "" : util.thread.tempVars[args.VAR];
    }

    changeThreadVariable (args, util) {
        if (util.thread.tempVars === undefined) util.thread.tempVars = {};
        const current = Number(util.thread.tempVars[args.VAR] || 0);
        util.thread.tempVars[args.VAR] = current + Number(args.NUM || 0);
    }
}

function main () {
    const project = process.argv[2] || path.join(ROOT, "build", "np5.sb3");
    const seconds = Number(process.argv[3] || 5);
    // 30 is what scratch.mit.edu runs at; 60 what TurboWarp does by default.
    const fps = Number(process.argv[4] || 60);
    const json = process.argv.includes("--json");
    // Two green flags in a row: run, press stop, run again. A project whose
    // repaint gate keeps a value across runs draws nothing the second time.
    const twice = process.argv.includes("--twice");
    // `--repeat`: leave `Player.repeat` at 1, so a test can see a second pass
    // of the song (the arrange window's Space replay is exactly that).
    const keepRepeat = process.argv.includes("--repeat");
    // Every pitch, pan and volume a voice is given, per sounding note. A bend
    // or a fader has to reach the note that is already playing, and there is no
    // audio to hear that with, so the numbers the voice sends to the engine are
    // the evidence:
    //
    //   set effect PITCH / PAN -> sound_seteffectto, by EFFECT name
    //   set volume to          -> sound_setvolumeto
    //
    // All three go through `soundBank.setEffects(target)` and the engine
    // re-syncs live players for each -- AudioEngine's chain is
    // [PanEffect, PitchEffect, VolumeEffect] and EffectChain.setEffectsFromTarget
    // falls back to `target.volume` when `soundEffects` has no entry for it --
    // so a value appearing here twice with two different numbers is a note that
    // really was re-tuned, not a note that was restarted.
    const tracePitch = process.argv.includes("--pitch");
    const traceMix = process.argv.includes("--mix");
    // `--plays`: how many times each voice started its sound. A note longer
    // than its sample has to replay it -- Scratch cannot loop a sound and
    // `playSound` restarts from the first frame -- so this is the count that
    // says the retrigger in `voice.inc.jsw` really happens.
    const tracePlays = process.argv.includes("--plays");
    // Every key the keyboard draws lit, per frame: the lights come from the
    // score (`Piano.end`), so a test can check them against the song it wrote --
    // a key that stays lit after its note is over is a seek that skipped the
    // note-offs, and there is nothing to hear that with.
    const traceLights = process.argv.includes("--lights");
    const stallAt = process.argv.indexOf("--stall");
    const stall = stallAt > 0 ? Number(process.argv[stallAt + 1] || 0) : 0;
    // `--pace`: how evenly the clock advances. Every time `Tick.tick` moves, the
    // wall-clock gap since the last move is recorded, so a stutter shows up as a
    // max far above the median even when the average rate is right. Also reports
    // the worst gap between `_step`s, which is the frame the sequencer took.
    const tracePace = process.argv.includes("--pace");
    // `--keys s,ArrowDown,Space`: keys tapped in that order, a quarter second
    // apart, so a page driven from the keyboard can be tested without a browser.
    const keysAt = process.argv.indexOf("--keys");
    // `Space` is spelled out here but is a single space to the VM: its
    // `_keyStringToScratchKey` maps `' '` and nothing else, so a literal
    // "Space" would be pressed and never be seen as the space bar. `Comma` and
    // `Period` are spelled out for a duller reason: the list itself is
    // comma-separated, so a bare "," cannot be written in it.
    const keys = keysAt > 0 && process.argv[keysAt + 1]
        ? process.argv[keysAt + 1].split(",").map((key) => key.trim()).filter(Boolean)
            .map((key) => (key === "Space" ? " " : key === "Comma" ? "," : key === "Period" ? "." : key))
        : [];
    // `--keygap 900`: how far apart those taps are, in milliseconds. A page
    // behind the loader's paste box cannot be answered on the quarter-second
    // schedule -- the parse and its four paced steps take a second on their own.
    const gapAt = process.argv.indexOf("--keygap");
    const keyGap = gapAt > 0 ? Number(process.argv[gapAt + 1]) : 250;
    // `--keyat 1500`: when the first tap lands, in milliseconds. A page whose
    // last note is not the last screen has to be *after* the song has ended,
    // and a quarter second into the run is still the first bar.
    const atArg = process.argv.indexOf("--keyat");
    const keyAt = atArg > 0 ? Number(process.argv[atArg + 1]) : 400;
    // `--keyhold MS`: how long each tap is held. 120 ms is two frames at 30 fps,
    // which is all a normal run needs -- but `--art` replays every stroke and a
    // step can take longer than that, so a press can fall *between* two steps and
    // the project never sees it. A capture that presses a key uses a longer hold.
    const holdAt = process.argv.indexOf("--keyhold");
    const keyHold = holdAt > 0 ? Number(process.argv[holdAt + 1]) : 120;
    // Every key this run posted, `down x @405` / `up x @530`: a page driven from
    // the keyboard is the one thing a test cannot see, and "the cursor landed two
    // sections on instead of one" is either the project or the harness.
    const keyLog = [];
    // `--click X,Y` with `--click-at MS`: one pointer click at a moment in the
    // run. `X,Y` are canvas pixels -- 0,0 at the top left, the stage's own size
    // -- which is what `mouse.postData` takes; at the design size they are the
    // same numbers as the page's design coordinates. The page is driven by the pointer as
    // much as by the keyboard -- a section name, a row, a chevron, a dropdown --
    // and none of that was reachable from a test until this existed. A section
    // tab that only answered to a key is exactly the bug it now catches.
    const clickAtArg = process.argv.indexOf("--click");
    const click = clickAtArg > 0
        ? process.argv[clickAtArg + 1].split(",").map(Number)
        : null;
    const clickWhenAt = process.argv.indexOf("--click-at");
    const clickWhen = clickWhenAt > 0 ? Number(process.argv[clickWhenAt + 1]) : 1200;
    // `--click2 X,Y --click2-at MS`: a *second* press, after the first. A menu is
    // two clicks -- open it, then choose -- and a test that can only press once
    // can only prove the menu opens.
    const click2AtArg = process.argv.indexOf("--click2");
    const click2 = click2AtArg > 0
        ? process.argv[click2AtArg + 1].split(",").map(Number)
        : null;
    const click2WhenAt = process.argv.indexOf("--click2-at");
    const click2When = click2WhenAt > 0 ? Number(process.argv[click2WhenAt + 1]) : 2400;
    // `--drag X,Y,DY`: a press at (X, Y), a move to (X, Y + DY) with the button
    // still down, and a release there. A click cannot test a control that is
    // driven by a gesture -- the arrange window's pitch knob is one, and so is
    // every slider whose travel is longer than its track.
    const dragAt = process.argv.indexOf("--drag");
    const drag = dragAt > 0 ? process.argv[dragAt + 1].split(",").map(Number) : null;
    // `--dragx X,Y,DX`: the same gesture sideways, for the controls whose travel
    // is horizontal -- a channel fader, the master, the zoom sliders.
    const dragxAt = process.argv.indexOf("--dragx");
    const dragx = dragxAt > 0 ? process.argv[dragxAt + 1].split(",").map(Number) : null;
    // `--draghold`: the button stays down for the rest of the run, which is how
    // a test sees a control that must keep saying something *while* it is held.
    const dragHold = process.argv.includes("--draghold");
    const answerAt = process.argv.indexOf("--answer");
    const dumps = [];
    for (let i = 0; i < process.argv.length; i += 1) {
        if (process.argv[i] === "--dump" && process.argv[i + 1]) dumps.push(process.argv[i + 1]);
    }
    const answer = answerAt > 0 && process.argv[answerAt + 1]
        ? fs.readFileSync(process.argv[answerAt + 1], "utf8").trim()
        : "";
    // `--stage 960x720`: the logical stage the player hands the project. The
    // screen is measured, not configured, so this is how a test exercises a
    // resolution other than the 480 x 360 default.
    const stageAt = process.argv.indexOf("--stage");
    const stageSize = stageAt > 0
        ? (process.argv[stageAt + 1] || "480x360").split("x").map(Number)
        : [480, 360];
    // `--fov 400`: the FOV knob before the green flag, so a test can check the
    // height cap that keeps the keyboard on stage.
    const fovAt = process.argv.indexOf("--fov");
    const startFov = fovAt > 0 ? Number(process.argv[fovAt + 1]) : null;
    // `--filter 2`: the FILTER setting before the green flag, so a test can
    // check what OFF / AUDIO / FULL do to the picture and the note count.
    const filterAt = process.argv.indexOf("--filter");
    const startFilter = filterAt > 0 ? Number(process.argv[filterAt + 1]) : null;
    // `--var Set.hud=0` (repeatable): any Stage variable before the green flag.
    // Used to measure what a piece of the picture costs, and to set a knob a test
    // is about without a settings-page key sequence.
    const varOverrides = [];
    for (let i = 0; i < process.argv.length; i += 1) {
        if (process.argv[i] === "--var" && process.argv[i + 1]) {
            const [name, value] = process.argv[i + 1].split("=");
            varOverrides.push([name, Number(value)]);
        }
    }

    // `--scan-mid FILE`: the project is a costume reader, not the player. There
    // is no renderer here, so `touching color?` is answered from the file the
    // costumes were packed from -- which is exact, because the packer puts the
    // file's bits in the PNG in this order. The reader must be a 1x1 sprite
    // named `reader` (or `--scan-reader`), and the loader announces the chunk
    // in a Stage variable (`Load.chunk`).
    const scanAt = process.argv.indexOf("--scan-mid");
    const scanMid = scanAt > 0 ? process.argv[scanAt + 1] : null;
    const scanData = scanMid ? fs.readFileSync(scanMid) : null;
    const scanReaderAt = process.argv.indexOf("--scan-reader");
    const scanReader = scanReaderAt > 0 ? process.argv[scanReaderAt + 1] : "reader";
    const scanChunkAt = process.argv.indexOf("--scan-chunk");
    const scanChunkVar = scanChunkAt > 0 ? process.argv[scanChunkAt + 1] : "Load.chunk";
    const scanDoneAt = process.argv.indexOf("--scan-done");
    const scanDoneVar = scanDoneAt > 0 ? process.argv[scanDoneAt + 1] : "Load.line1";
    const scanTrace = process.argv.includes("--scan-trace");
    const scanManifestAt = process.argv.indexOf("--scan-manifest");
    const scanManifest = scanManifestAt > 0
        ? JSON.parse(fs.readFileSync(process.argv[scanManifestAt + 1], "utf8")) : null;
    const scanResource = process.argv.includes("--scan-resource");
    let scanCalls = 0;
    const scanDoneValue = process.argv.includes("--scan-done-value")
        ? process.argv[process.argv.indexOf("--scan-done-value") + 1]
        : "Done";
    const SCAN_W = 480;
    const SCAN_H = 360;
    const SCAN_COLS = scanManifest ? scanManifest.cols : 478;
    const SCAN_ROWS = scanManifest ? scanManifest.rows : 358;
    const SCAN_CAP = scanManifest ? scanManifest.capacity : ((SCAN_COLS * SCAN_ROWS) >> 3);
    const SCAN_TOP = scanManifest ? scanManifest.band : 1;

    const vm = new VirtualMachine();
    vm.runtime.currentStepTime = 1000 / fps;
    vm.extensionManager.addBuiltinExtension("lmsTempVars2", TempVariablesStub);

    const stageValue = (name) => {
        const stage = vm.runtime.getTargetForStage();
        for (const value of Object.values(stage.variables)) {
            if (value.name === name) return value.value;
        }
        return undefined;
    };
    const setStageValue = (name, value) => {
        const stage = vm.runtime.getTargetForStage();
        for (const item of Object.values(stage.variables)) {
            if (item.name === name) item.value = value;
        }
    };
    // `sprite.name`: a variable on the target called `sprite`, beside the Stage.
    // A sprite's scratch is where the numbers behind a *drawing* live -- how
    // many digits a bar number was split into, say -- and none of it is
    // reachable through the Stage, so `--vars` reads both. The Stage is tried
    // first, because a Stage name has a dot in it too (`Song.endTick`).
    const anyValue = (name) => {
        const onStage = stageValue(name);
        if (onStage !== undefined) return onStage;
        const dot = name.indexOf(".");
        if (dot < 0) return undefined;
        const target = vm.runtime.targets.find((item) =>
            item.isOriginal && item.getName() === name.slice(0, dot));
        if (!target) return undefined;
        const variable = target.lookupVariableByNameAndType(name.slice(dot + 1), "");
        return variable ? variable.value : undefined;
    };
    const clones = () => vm.runtime.targets.filter((target) => !target.isOriginal).length;

    // `--vars A,B`: the value of those Stage variables at the end. A test can
    // read the settings page and the sprite's own view from the JSON; this is
    // for the numbers neither of them exposes -- the measured stage, the pen
    // font's scale, where the HUD strip sits.
    const varsAt = process.argv.indexOf("--vars");
    const varNames = varsAt > 0 && process.argv[varsAt + 1]
        ? process.argv[varsAt + 1].split(",").map((name) => name.trim()).filter(Boolean)
        : [];

    // min / median / p95 / max of a sample, rounded to whole milliseconds: the
    // shape of a stutter, not just its average.
    const summary = (values) => {
        if (!values.length) return null;
        const sorted = [...values].sort((a, b) => a - b);
        const at = (f) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * f))];
        return {
            n: sorted.length,
            min: Math.round(sorted[0]),
            median: Math.round(at(0.5)),
            p95: Math.round(at(0.95)),
            max: Math.round(sorted[sorted.length - 1])
        };
    };

    // Pen is the screen here: with no renderer at all the pen blocks throw, so
    // the probe needs one anyway, and counting the strokes is how "did the
    // keyboard draw" is answered without a screen.
    // `--art` reconstructs the screen from the pen calls instead of counting
    // them: the project's whole picture is horizontal runs, so replaying the
    // strokes into a bitmap and printing the top of it is the only way to see
    // what the text block actually says without a browser. A stroke's diameter
    // matters -- `clearHud` and `clearStage` erase with a thick line -- so the
    // replay paints an area, not a hairline.
    const art = process.argv.includes("--art");
    // `--text 180,168,156,144,132`: read those lines of the screen back as
    // characters, which is how a test checks what the debug block *says* rather
    // than which variables it was built from.
    const textAt = process.argv.indexOf("--text");
    const hudLines = textAt > 0 && process.argv[textAt + 1]
        ? process.argv[textAt + 1].split(",").map(Number)
        : [];
    // Where the first character of the scanned lines starts. The HUD begins at
    // the left margin (-232), a terminal page begins at column 5 of the grid
    // (-200), and the cell boundaries have to line up with the text or every
    // glyph reads as a question mark.
    const originAt = process.argv.indexOf("--text-origin");
    const textOrigin = originAt > 0 && process.argv[originAt + 1]
        ? Number(process.argv[originAt + 1])
        : -232;
    // A page is wider than the 60 cells a HUD line uses.
    const cellsAt = process.argv.indexOf("--text-cells");
    const textCells = cellsAt > 0 && process.argv[cellsAt + 1]
        ? Number(process.argv[cellsAt + 1])
        : 60;
    const W = stageSize[0], H = stageSize[1];
    const pixels = art ? new Uint8Array(W * H) : null;
    // The pen's colour, because the project clears by *painting* the paper
    // colour over the stage rather than by `erase all` -- `Pen.eraseAll()`
    // would take the HUD with it. A replay that ignores colour paints the erase
    // bands as ink and the whole stage comes out black.
    const PAPER = "101418";
    const colorOf = (state) => {
        // Same shape as `diameterOf`: this fork hands the attributes object
        // itself, so `color4f` is on `state` and not on `state.penAttributes`.
        const c = !state ? null
            : state.color4f ? state.color4f
                : state.penAttributes ? state.penAttributes.color4f : null;
        if (!c) return "ffffff";
        const hex = [c[0], c[1], c[2]]
            .map((v) => Math.max(0, Math.min(255, Math.round(Number(v) * 255))))
            .map((v) => v.toString(16).padStart(2, "0"))
            .join("");
        return hex;
    };
    const thinRuns = art ? [] : null;
    // A thick paper stroke is the eraser, and it only takes the runs it
    // actually covers. Erasing the whole list was wrong once the HUD moved to a
    // strip that survives a repaint: the scene fill wipes the *scene*, and a
    // blanket wipe also threw away the block that is still on screen, so the
    // readback depended on whether the last frame happened to repaint the HUD.
    const eraseRuns = (x0, y0, x1, y1, r) => {
        const top = Math.max(y0, y1) + r, bottom = Math.min(y0, y1) - r;
        const left = Math.min(x0, x1) - r, right = Math.max(x0, x1) + r;
        let w = 0;
        for (let i = thinRuns.length - 1; i >= 0; i -= 1) {
            const [y, runX0, runX1] = thinRuns[i];
            if (y <= top && y >= bottom && runX1 >= left && runX0 <= right) {
                thinRuns.splice(i, 1);
                w += 1;
            }
        }
        return w;
    };
    // this fork hands `penLine` the attributes object itself, not the pen state
    // around it (`scratch-vm-develop/src/extensions/scratch3_pen/index.js`
    // passes `penState.penAttributes`), so the diameter is `state.diameter`.
    // Reading `state.penAttributes.diameter` silently gave every stroke a width
    // of one, which turned the erase bands into hairlines and made every `--art`
    // capture show yesterday's text underneath today's.
    const diameterOf = (state) => {
        const value = !state ? 0
            : state.diameter !== undefined ? state.diameter
                : state.penAttributes ? state.penAttributes.diameter : 0;
        const n = Number(value);
        // The project clears the stage with pen size `Infinity`; a real
        // renderer makes that a dot the size of the layer, so the art replay
        // has to as well or yesterday's text stays under today's.
        if (n === Infinity) return Math.max(W, H) * 2;
        return Number.isFinite(n) && n > 0 ? n : 1;
    };
    // What one pixel's ink *is*, as a level: 0 is the paper, and 1..15 is the
    // stroke's brightness, so `--crop` can draw the picture in shades instead of
    // "something was here". A UI is drawn in near-blacks a few steps apart --
    // a panel, its edge, its shadow -- and a binary map of it is a solid block.
    const levelOf = (color) => {
        // Paper, within a few units: the pen keeps its colour in HSB and a
        // round-trip through it lands a step or two off the hex the project
        // wrote (#101418 comes back as #0b0f13), which made the whole stage
        // read as ink.
        const probe = String(color ?? "").replace("#", "");
        if (probe.length >= 6) {
            const off = (i) => Math.abs(parseInt(probe.slice(i, i + 2), 16) -
                                       parseInt(PAPER.slice(i, i + 2), 16));
            if (off(0) <= 6 && off(2) <= 6 && off(4) <= 6) return 0;
        }
        const hex = probe;
        if (hex.length < 6) return 15;
        const r = parseInt(hex.slice(0, 2), 16);
        const g = parseInt(hex.slice(2, 4), 16);
        const b = parseInt(hex.slice(4, 6), 16);
        const lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
        return Math.max(1, Math.min(15, Math.round(lum / 17)));
    };
    const paint = (x0, y0, x1, y1, diameter, color) => {
        if (!art) return;
        const value = levelOf(color);
        // pen coordinates are stage coordinates: -240..240, -180..180, y up
        const px = (x) => Math.round(x + W / 2);
        const py = (y) => Math.round(H / 2 - y);
        const r = Math.max(1, Math.round(diameter)) / 2;
        const ax = px(x0), ay = py(y0), bx = px(x1), by = py(y1);
        const steps = Math.max(Math.abs(bx - ax), Math.abs(by - ay), 1);
        for (let i = 0; i <= steps; i += 1) {
            const cx = ax + ((bx - ax) * i) / steps;
            const cy = ay + ((by - ay) * i) / steps;
            for (let dy = -r; dy <= r; dy += 1) {
                for (let dx = -r; dx <= r; dx += 1) {
                    const x = Math.round(cx + dx), y = Math.round(cy + dy);
                    if (x >= 0 && x < W && y >= 0 && y < H) pixels[y * W + x] = value;
                }
            }
        }
    };
    // The font, to turn the strokes back into characters. A glyph is a list of
    // horizontal runs, so a cell of the screen is recognisable by which runs
    // land in it -- which is the only way to *read* the text block from here.
    const fontOf = () => {
        const read = (name) => JSON.parse(fs.readFileSync(
            path.join(ROOT, "userspace", "np5", "assets", "lists", `Font.${name}.jsa`), "utf8"));
        const chars = read("chars"), start = read("start"), runs = read("runs");
        const table = [];
        for (let i = 0; i < chars.length; i += 1) {
            const glyph = [];
            // `Font.start` is 1-based into `Font.runs`, the same way the
            // project's `text` block reads it (`Font.runs.get(a)` is `runs[a-1]`).
            for (let a = start[i] - 1; a < start[i + 1] - 1; a += 3) {
                // rows are drawn downwards from the line's y, so a run's screen
                // y is `lineY - row`
                glyph.push([runs[a], runs[a + 1], runs[a + 2]]);
            }
            table.push([chars[i], glyph]);
        }
        return table;
    };
    // Every run thinner than the width of a glyph, by `y|x0|x1`: the erase
    // bands and the note bodies are thick, and including them would make every
    // cell match nothing.
    const runSet = () => {
        const seen = new Set();
        for (const [y, x0, x1, d] of thinRuns) {
            seen.add(`${y}|${x0}|${x1}`);
        }
        return seen;
    };
    // Pixels, not runs: the pen also stamps a point where it goes down, and a
    // point plus a line is the same ink as the line. Expanding the runs of one
    // cell into the pixels they cover makes the comparison exact both ways, so
    // a cell only reads as a character when nothing else is in it.
    const textOf = (lineY) => {
        const font = fontOf();
        let out = "";
        for (let col = 0; col < textCells; col += 1) {
            const cellX = textOrigin + col * 8;
            const ink = new Set();
            for (const [y, x0, x1] of thinRuns) {
                // The whole glyph box, rows 0..14. It fits because a line is
                // `Term.pitch` (18) from the next one: the row above's lowest
                // descender lands four rows *above* this baseline, outside the
                // box. A narrower window was how punctuation went missing --
                // `"` and `(` reach up to rows 1 and 2, above every letter.
                if (y >= lineY - 14 && y <= lineY && x0 >= cellX && x1 <= cellX + 7) {
                    for (let x = x0; x <= x1; x += 1) ink.add(`${lineY - y}|${x - cellX}`);
                }
            }
            if (ink.size === 0) {
                out += " ";
                continue;
            }
            let found = "?";
            for (const [ch, glyph] of font) {
                const want = new Set();
                for (const [x, row, w] of glyph) {
                    for (let i = 0; i < w; i += 1) want.add(`${row}|${x + i}`);
                }
                if (want.size !== ink.size) continue;
                let same = true;
                for (const key of want) {
                    if (!ink.has(key)) {
                        same = false;
                        break;
                    }
                }
                if (same) {
                    found = ch;
                    break;
                }
            }
            out += found;
        }
        return out.replace(/\s+$/, "");
    };

    // `--crop x,y,w,h`: the pen bitmap at one character per *pixel*, which is
    // the only resolution a falling note has. The 8 x 15 glyph grid above is
    // for text; a note body is two pixels wide and disappears into a cell.
    const cropAt = process.argv.indexOf("--crop");
    const crop = cropAt > 0 ? process.argv[cropAt + 1].split(",").map(Number) : null;
    // Brightness, coarse enough to read: paper, then five steps of ink. The
    // pixel holds a *level* 0..15, so this has to be a function and not an index
    // into a short string -- indexing past it printed `undefined` over the whole
    // capture and the art rows were filtered out as noise.
    const shadeOf = (level) => {
        if (level <= 0) return " ";
        if (level <= 2) return ".";
        if (level <= 4) return ":";
        if (level <= 6) return "-";
        if (level <= 9) return "=";
        if (level <= 12) return "+";
        return "#";
    };
    const cropText = () => {
        const [cx, cy, cw, ch] = crop;
        const rows = [];
        for (let y = 0; y < ch; y += 1) {
            let line = "";
            for (let x = 0; x < cw; x += 1) {
                const px = cx + x;
                const py = cy + y;
                const inside = px >= 0 && px < W && py >= 0 && py < H;
                line += inside ? shadeOf(pixels[py * W + px]) : " ";
            }
            rows.push(line);
        }
        return rows.join("\n");
    };

    const artText = () => {
        // One character per 8x15 glyph cell, which is the font's own grid.
        const rows = [];
        for (let row = 0; row * 15 < H; row += 1) {
            let line = "";
            for (let col = 0; col * 8 < W; col += 1) {
                let ink = 0;
                for (let y = row * 15; y < (row + 1) * 15 && y < H; y += 1) {
                    for (let x = col * 8; x < (col + 1) * 8 && x < W; x += 1) {
                        ink += pixels[y * W + x];
                    }
                }
                line += ink > 0 ? "#" : " ";
            }
            rows.push(line.replace(/\s+$/, ""));
        }
        while (rows.length && rows[rows.length - 1] === "") rows.pop();
        return rows.join("\n");
    };

    const pen = { strokes: 0, clears: 0 };
    // `--stroke-hist`: where the strokes land, in a 24 x 18 grid over the stage.
    // A pen frame costs what it draws, and "the screen is slow" is answered by
    // *where* the eighteen thousand strokes went, not how many. One array index
    // per stroke, no allocation.
    const strokeHist = process.argv.includes("--stroke-hist") ? new Float64Array(24 * 18) : null;
    const histHit = (x0, y0, x1, y1) => {
        if (!strokeHist) return;
        const hx = Math.floor(((x0 + x1) / 2 + stageSize[0] / 2) / stageSize[0] * 12);
        const vy = Math.floor(((y0 + y1) / 2 + stageSize[1] / 2) / stageSize[1] * 9);
        const gx = Math.max(0, Math.min(23, hx));
        const gy = Math.max(0, Math.min(17, 17 - vy));
        strokeHist[gy * 24 + gx] += 1;
    };
    // `touching edge` is how the project measures the stage, and the VM asks
    // the renderer for the drawable's bounds. A real renderer has them; this
    // stub tracks the positions the VM hands it, so the measured path (not
    // just the fallback) runs here too. The probe's costume is the 2 x 2
    // `Frame`, so its bounds are one pixel either side of the target.
    const drawables = new Map();
    let nextDrawable = 1;
    const renderer = {
        _skin: 1, createPenSkin () { return 1; }, createDrawable () { return nextDrawable++; },
        markDrawableAsNoninteractive () {}, updateDrawableSkinId () {},
        setUseHighQualityRender () {},
        getFencedPositionOfDrawable (id, position) {
            // The costume reader works inside a one-pixel border, so its
            // integer positions never reach a fence -- and this stub's fence
            // is written for the 2 x 2 probe, not a 1 x 1 reader.
            if (scanMid) return position;
            // The real player runs with fencing on (the project's stage
            // comment is not carried into the packager), so a 2 x 2 probe
            // stops with its centre one pixel inside the edge. Without the
            // clamp the probe walks to the edge itself and measures two
            // pixels over, which is not what the browser does.
            if (!vm || !vm.runtime) return position;
            const maxX = vm.runtime.stageWidth / 2 - 1;
            const maxY = vm.runtime.stageHeight / 2 - 1;
            return [
                Math.max(-maxX, Math.min(maxX, position[0])),
                Math.max(-maxY, Math.min(maxY, position[1]))
            ];
        },
        getCurrentSkinSize () { return [2, 2]; },
        // `touching color?` is the reader's whole readback. With no renderer,
        // the answer comes from the packed file: the demo puts byte `i`'s bit 7
        // on the top-left pixel, so a pixel at (col,row) is bit
        // `7 - (i & 7)` of byte `i = (row*480 + col) >> 3` of that chunk.
        isTouchingColor (drawableID, color3b, mask3b) { // eslint-disable-line no-unused-vars
            if (!scanData) return false;
            const target = vm.runtime.targets.find((item) => item.drawableID === drawableID);
            if (!target || target.getName() !== scanReader) return false;
            if (scanTrace && scanCalls < 40) {
                scanCalls += 1;
                const c0 = Math.round(target.x + SCAN_W / 2) - 2;
                const r0 = Math.round(179 - target.y) - SCAN_TOP;
                const p0 = r0 * SCAN_COLS + c0;
                const b0 = p0 >= 0 && p0 < SCAN_CAP * 8
                    ? ((scanData[p0 >> 3] >> (7 - (p0 & 7))) & 1) : -1;
                console.error("scan", target.x, target.y, c0, r0, b0);
            }
            const col = Math.round(target.x + SCAN_W / 2) - 2;
            const row = Math.round(179 - target.y) - SCAN_TOP;
            if (col < 0 || col >= SCAN_COLS || row < 0 || row >= SCAN_ROWS) return false;
            const chunk = Math.max(1, Number(stageValue(scanChunkVar) || 1));
            const pixel = row * SCAN_COLS + col;
            const at = (chunk - 1) * SCAN_CAP + (pixel >> 3);
            const bit = at < scanData.length ? ((scanData[at] >> (7 - (pixel & 7))) & 1) : 0;
            // The palette is white paper / black ink: a set bit is black.
            const black = color3b[0] < 128 && color3b[1] < 128 && color3b[2] < 128;
            return black ? bit === 1 : bit === 0;
        },
        updateDrawablePosition (id, position) { drawables.set(id, position); },
        getBounds (id) {
            const position = drawables.get(id) || [0, 0];
            return {
                left: position[0] - 1,
                right: position[0] + 1,
                bottom: position[1] - 1,
                top: position[1] + 1
            };
        },
        penClear () {
            pen.clears += 1;
            if (art) pixels.fill(0);
        },
        // This fork of scratch-vm's pen extension passes only the position; the
        // colour and the diameter live in `penState.penAttributes`, which is
        // also what a real sketch of the call would need for the thickness.
        penPoint (skin, state, x, y) {
            pen.strokes += 1;
            histHit(x, y, x, y);
            const d = diameterOf(state);
            if (!state || state === undefined) throw new Error("pen state");
            paint(x, y, x, y, d, colorOf(state));
            // A dot can be an eraser too: `fillRows` starts every band with a
            // pen-down, so the strip fill and the scene fill both begin with a
            // thick paper point.
            if (art && colorOf(state) === PAPER && d >= 50) eraseRuns(x, y, x, y, Math.max(1, Math.round(d)) / 2);
            if (art && d <= 2 && colorOf(state) !== PAPER) {
                thinRuns.push([Math.round(y), Math.round(x), Math.round(x), d]);
            }
        },
        penLine (skin, state, x0, y0, x1, y1) {
            pen.strokes += 1;
            histHit(x0, y0, x1, y1);
            const d = diameterOf(state);
            paint(x0, y0, x1, y1, d, colorOf(state));
            // A thick line is `fillRows` painting a band: the scene fill, the
            // HUD strip, a terminal page. Whatever it covers is gone.
            if (art && colorOf(state) === PAPER && d >= 50) eraseRuns(x0, y0, x1, y1, Math.max(1, Math.round(d)) / 2);
            if (art && d <= 2 && colorOf(state) !== PAPER) {
                thinRuns.push([Math.round(y0), Math.round(x0), Math.round(x1), d]);
            }
        },
        penStamp () {},
        createDrawableGroup () { return 0; }, destroyDrawable () {},
        updateDrawableVisible () {},
        updateDrawableDirectionScale () {}, updateDrawableEffect () {},
        updateDrawableRotationCenter () {}, updateDrawableScale () {},
        setDrawableOrder () {}, draw () {},
        // A click makes the VM ask what drawable is under the pointer. There is
        // no picture here, so nothing is -- `-1` falls through to the stage,
        // which is all a pen project needs: its controls read `mouseX`/`mouseY`
        // rather than `when this sprite clicked`.
        pick () { return -1; }
    };

    // note index -> the distinct pitches that voice was given, in order
    const pitchTrace = new Map();
    const lights = [];
    // What SCRATCH sound mode asked the music extension for. The block takes a
    // one-based GM number and folds it through the extension's own table, so the
    // number itself is the only thing that can be checked without hearing it.
    const instruments = [];
    // note index -> the distinct values of one parameter that voice was given
    const mixTrace = new Map();
    const recordMix = (util, name, value) => {
        const variable = util.target.lookupVariableByNameAndType("_i", "");
        const key = variable ? Number(variable.value) : 0;
        if (key <= 0) return;
        let perVoice = mixTrace.get(name);
        if (!perVoice) mixTrace.set(name, (perVoice = new Map()));
        const seen = perVoice.get(key) || [];
        if (seen[seen.length - 1] !== value) seen.push(value);
        perVoice.set(key, seen);
    };
    // voice -> how many times it started its sound
    // `--prims`: count primitive calls. The one number that says what a change
    // cost the VM rather than what it looked like -- a frame's work is opcodes,
    // and two runs that reach the same tick in the same frames can differ by
    // millions of them.
    let primitiveCalls = 0;
    if (process.argv.includes("--prims")) {
        for (const name of Object.keys(vm.runtime._primitives)) {
            const original = vm.runtime._primitives[name];
            if (typeof original !== "function") continue;
            vm.runtime._primitives[name] = (args, util) => {
                primitiveCalls += 1;
                return original(args, util);
            };
        }
    }
    // How many clones were actually made: the number of notes that *sounded*,
    // which is the number a plan may never reduce.
    let clonesMade = 0;
    if (process.argv.includes("--clones")) {
        // The runtime's own event, not the opcode: a compiled project calls the
        // clone block without going through `_primitives`, so patching the
        // opcode counted nothing at all.
        vm.runtime.on("targetWasCreated", (target) => {
            if (target && target.isOriginal === false) clonesMade += 1;
        });
    }
    const playTrace = new Map();
    // `--sounds`: how many times each *named* sound was started, which is how a
    // sound the player starts outside a voice -- the metronome -- can be
    // counted. A bank note has no name here (it is `s12` on a synth sprite) and
    // is left out.
    const soundTrace = new Map();
    const traceSounds = process.argv.includes("--sounds");
    if (traceSounds) {
        const playSound = vm.runtime._primitives.sound_play;
        vm.runtime._primitives.sound_play = (args, util) => {
            const name = String(args.SOUND_MENU ?? args.SOUND ?? "");
            soundTrace.set(name, (soundTrace.get(name) || 0) + 1);
            return playSound(args, util);
        };
    }
    if (tracePlays) {
        const playSound = vm.runtime._primitives.sound_play;
        vm.runtime._primitives.sound_play = (args, util) => {
            const variable = util.target.lookupVariableByNameAndType("_i", "");
            const key = variable ? Number(variable.value) : 0;
            if (key > 0) playTrace.set(key, (playTrace.get(key) || 0) + 1);
            return playSound(args, util);
        };
    }
    if (tracePitch || traceMix) {
        const setEffect = vm.runtime._primitives.sound_seteffectto;
        vm.runtime._primitives.sound_seteffectto = (args, util) => {
            const effect = String(args.EFFECT).toUpperCase();
            if (tracePitch && effect === "PITCH") {
                const variable = util.target.lookupVariableByNameAndType("_i", "");
                const key = variable ? Number(variable.value) : 0;
                const value = Number(args.VALUE);
                const seen = pitchTrace.get(key) || [];
                if (seen[seen.length - 1] !== value) seen.push(value);
                pitchTrace.set(key, seen);
            }
            if (traceMix && effect === "PAN") recordMix(util, "pan", Number(args.VALUE));
            return setEffect(args, util);
        };
        const setVolume = vm.runtime._primitives.sound_setvolumeto;
        vm.runtime._primitives.sound_setvolumeto = (args, util) => {
            // The block's input is named VOLUME here and VALUE on `set effect`,
            // and an argument read from a report goes through `util` -- hence
            // the cast to a number rather than trusting the field.
            if (traceMix) recordMix(util, "volume", Number(args.VOLUME ?? args.VALUE));
            return setVolume(args, util);
        };
    }

    // The ask block is a promise: answer it as soon as it is put up, or the
    // green-flag script never gets past the input box. There is one question now
    // (the song -- a black MIDI's filter is a page, not a box), so every question
    // gets the same answer.
    vm.runtime.on("QUESTION", () => vm.runtime.emit("ANSWER", answer));

    // Before the load: targets capture `runtime.renderer` when they are made,
    // and `touching edge` on a target with no renderer answers false without
    // ever asking for bounds. The probe wants the measured path, not the
    // project's fallback.
    vm.runtime.renderer = renderer;
    vm.runtime.stageWidth = stageSize[0];
    vm.runtime.stageHeight = stageSize[1];
    return vm.loadProject(fs.readFileSync(project)).then(async () => {
        // A project's `_twconfig_` raises the clone cap for TurboWarp, and it is
        // applied while the project loads -- so this has to come after, or the
        // config reads it back. scratch.mit.edu has no such field and stops at
        // 300, which is the run FPS=30 stands for.
        if (fps <= 30) vm.runtime.runtimeOptions.maxClones = 300;
        // The project ships `"turbo":true` in its `_twconfig_`: without it the
        // sequencer ends a pass as soon as the pen asks for a redraw, and the
        // clock thread -- which is queued behind 250 pool voices -- ran 5 times
        // in 7 seconds instead of 210. The probe measures the player as it runs
        // in TurboWarp, so it turns the same thing on.
        vm.runtime.turboMode = true;
        if (process.argv.includes("--no-compiler")) vm.runtime.compilerOptions.enabled = false;
        if (!scanMid && stageValue("Tick.tick") === undefined) {
            console.error(`${path.basename(project)}: no Tick.tick on the Stage -- ` +
                          "an obfuscated build has no names to read; probe a plain one");
            process.exit(2);
        }
        // The screen was measured from `stageWidth`/`stageHeight` above; the
        // project may have changed them by now only if it asked TurboWarp to.
        vm.runtime.stageWidth = stageSize[0];
        vm.runtime.stageHeight = stageSize[1];
        if (startFov !== null) setStageValue("Piano.fov", startFov);
        if (startFilter !== null) setStageValue("Player.filter", startFilter);
        for (const [name, value] of varOverrides) setStageValue(name, value);
        // After the load, not before: the music extension is registered while the
        // project loads, so its primitives do not exist until then.
        const setInstrument = vm.runtime._primitives.music_midiSetInstrument;
        if (setInstrument) {
            vm.runtime._primitives.music_midiSetInstrument = (args, util) => {
                instruments.push(Math.round(Number(args.INSTRUMENT)));
                return setInstrument(args, util);
            };
        }
        const settingsState = () => ({
            black: Number(stageValue("Player.black") || 0),
            // The stride and how often it has changed: a black MIDI's picture
            // must thin itself once and stay there, not renumber every frame.
            stride: Number(stageValue("Piano.stride") || 0),
            strideHits: Number(stageValue("Piano.strideHits") || 0),
            window: Number(stageValue("Piano.window") || 0),
            hudPaints: Number(stageValue("Piano.hudPaints") || 0),
            fits: Number(stageValue("Piano.fits") || 0),
            filterMode: Number(stageValue("Player.filter") || 0),
            open: Number(stageValue("Set.open") || 0),
            cursor: Number(stageValue("Set.cursor") || 0),
            // The version the page draws, and the flags it is built from, so a
            // test can check that the two agree without hard-coding a release
            // number that version.jsw is supposed to be the only home of.
            verName: String(stageValue("Meta.name") || ""),
            verNum: String(stageValue("Meta.version") || ""),
            verBeta: Number(stageValue("Meta.beta") || 0),
            verRelease: Number(stageValue("Meta.isRelease") || 0),
            // How far the settings pane is scrolled, in design pixels: the page
            // is taller than its viewport, so "the cursor moved to row 15" and
            // "the reader can see row 15" are two different claims.
            scroll: Number(stageValue("Set.scroll") || 0),
            // The menu: whether it is up, what it is pointing at, and which of
            // its four pages of help is being read.
            home: Number(stageValue("Home.open") || 0),
            homeSel: Number(stageValue("Home.sel") || 0),
            homePage: Number(stageValue("Home.page") || 0),
            homeHp: Number(stageValue("Home.hp") || 0),
            homeLoad: Number(stageValue("Home.load") || 0),
            homeLoadErr: Number(stageValue("Home.loadErr") || 0),
            // The filter page: which answer is under its cursor, which one was
            // taken, and what the pass behind it has taken out so far.
            filterSel: Number(stageValue("Home.filterSel") || 0),
            filterMode: Number(stageValue("Player.filterMode") || 0),
            prunePct: Number(stageValue("Load.prunePct") || 0),
            dropped: Number(stageValue("Load.dropped") || 0),
            pruned: Number(stageValue("Load.pruned") || 0),
            // The progress step the load screen is showing, and what the loader
            // measured: the work alone, without the screen's own pacing.
            homeStage: Number(stageValue("Home.stage") || 0),
            loadMs: Number(stageValue("Load.ms") || 0),
            fade: Number(stageValue("Set.fade") || 0),
            sound: Number(stageValue("Set.sound") || 0),
            glow: Number(stageValue("Set.glow") || 0),
            keys: Number(stageValue("Set.keys") || 0),
            hud: Number(stageValue("Set.hud") || 0),
            horizon: Number(stageValue("Piano.horizon") || 0),
            depth: Number(stageValue("Piano.depth") || 0),
            fov: Number(stageValue("Piano.fov") || 0),
            // The player's own three knobs, read back so a test can see that the
            // page stored what the key asked for before looking for the number
            // at the engine.
            master: Number(stageValue("Mix.master") || 0),
            pan: Number(stageValue("Mix.masterPan") || 0),
            masterPitch: Number(stageValue("Mix.masterPitch") || 0),
            // The transport's two: whether the song restarts itself, and the
            // practice speed it restarts at.
            repeat: Number(stageValue("Set.repeat") || 0),
            speed: Number(stageValue("Set.speed") || 0)
        });
        // The debug block's own state: the text costs pen strokes, so what a
        // test can read back is the values it is built from -- which file is
        // loaded, how big it is, and which lyric line the playhead is inside.
        const hudState = () => ({
            title: String(stageValue("Song.title") ?? ""),
            kb: Number(stageValue("Song.kb") || 0),
            lyricCount: Number(stageValue("Song.lyricCount") || 0),
            lyric: Number(stageValue("Piano.lyric") || 0),
            lyricText: String((stageValue("Song.LyricText") || [])[Number(stageValue("Piano.lyric") || 0) - 1] ?? ""),
            nps: Number(stageValue("Player.nps") || 0),
            // The HUD's own strings, in the order `hudText` drew them. The block
            // is PTE now -- a proportional face has no glyph cells to match, so
            // this is how a test reads the line the player built.
            lines: (stageValue("Piano.hudLines") || []).map((line) => String(line ?? ""))
        });
        const runOnce = async () => {
            pen.strokes = 0;
            pen.clears = 0;
            pitchTrace.clear();
            mixTrace.clear();
            playTrace.clear();
            lights.length = 0;
            instruments.length = 0;
            vm.greenFlag();
            // The player opens on its menu now, and a probe that measured the
            // *picture* would measure the menu instead -- so unless `--home`
            // asks for the menu, `Home.open` is held at 0 for the whole run.
            // Held, not set once: `core` broadcasts `Home.show` from its own
            // green-flag thread and again when a song ends, so a one-shot
            // override is undone a step later and the menu paints itself over
            // the frame the test is reading. `--home` leaves the project to
            // itself, which is how a test drives the menu -- and how it sees the
            // menu come back when the song ends.
            const keepMenu = process.argv.includes("--home");
            // `--seek TICK`: jump the playhead, the way the clock's own resync
            // does after a stall -- tick, cursor and the clock's next deadline.
            // Applied from inside the stepping loop below, because the paste is
            // parsed by the *project* and only the VM's own steps advance it.
            const seekAt = process.argv.indexOf("--seek");
            let seekWant = seekAt > 0 ? Number(process.argv[seekAt + 1]) : 0;
            const started = Date.now();
            const rows = [];
            let steps = 0;
            let peakVoices = 0;
            let peakClones = 0;
            // A key is pressed for 120 ms and released, 250 ms apart: long
            // enough for two frames, short enough that nothing auto-repeats.
            let nextKey = 0;
            let keyDownAt = -1;
            let heldKey = "";
            let heldMods = [];
            let clickDone = false;
            let clickDownAt = -1;
            let click2Done = false;
            let click2DownAt = -1;
            let dragDone = 0;
            let dragDownAt = -1;
            const mouse = vm.runtime.ioDevices.mouse;
            const keyboard = vm.runtime.ioDevices.keyboard;
            // A stall is a hidden tab or a hitch: no frames at all for a while,
            // while the wall clock keeps running. The deadline moves with it so
            // the same amount of *playing* happens either way.
            const stallMs = stall * 1000;
            let deadline = started + seconds * 1000;
            let stalled = stallMs === 0;
            const tickGaps = [];
            const stepGaps = [];
            let lastTick = Number(stageValue("Tick.tick") || 0);
            let lastTickAt = started;
            let lastStepAt = started;
            while (Date.now() < deadline) {
                if (seekWant > 0 && Number(stageValue("Tick.active") || 0) === 1 &&
                    (stageValue("Player.EvTick") || []).length > 0) {
                    const rowTicks = stageValue("Player.EvTick");
                    let lo = 1;
                    let hi = rowTicks.length + 1;
                    while (lo < hi) {
                        const mid = Math.floor((lo + hi) / 2);
                        if (Number(rowTicks[mid - 1]) <= seekWant) lo = mid + 1; else hi = mid;
                    }
                    const stage = vm.runtime.getTargetForStage();
                    const put = (name, value) => {
                        for (const item of Object.values(stage.variables)) {
                            if (item.name === name) item.value = value;
                        }
                    };
                    put("Tick.tick", seekWant);
                    put("Player.cursor", lo);
                    put("Tick.nextAt", vm.runtime.ioDevices.clock.projectTimer() +
                        Number(stageValue("Tick.seconds") || 0.03));
                    seekWant = 0;
                }
                if (!stalled && Date.now() - started >= (seconds * 1000) / 2) {
                    stalled = true;
                    await new Promise((done) => setTimeout(done, stallMs));
                    deadline += stallMs;
                }
                const elapsed = Date.now() - started;
                if (click && !clickDone && elapsed >= clickWhen) {
                    mouse.postData({ x: click[0], y: click[1], isDown: true,
                                     canvasWidth: W, canvasHeight: H });
                    clickDone = true;
                    clickDownAt = elapsed;
                } else if (click && clickDone && clickDownAt >= 0 &&
                           elapsed - clickDownAt >= 90 && click2 === null) {
                    mouse.postData({ x: click[0], y: click[1], isDown: false,
                                     canvasWidth: W, canvasHeight: H });
                    clickDownAt = -1;
                }
                if (click2 && click && clickDownAt >= 0 && clickDone &&
                    elapsed - clickDownAt >= 90) {
                    mouse.postData({ x: click[0], y: click[1], isDown: false,
                                     canvasWidth: W, canvasHeight: H });
                    clickDownAt = -1;
                }
                if (click2 && !click2Done && elapsed >= click2When) {
                    mouse.postData({ x: click2[0], y: click2[1], isDown: true,
                                     canvasWidth: W, canvasHeight: H });
                    click2Done = true;
                    click2DownAt = elapsed;
                } else if (click2 && click2Done && click2DownAt >= 0 &&
                           elapsed - click2DownAt >= 90) {
                    mouse.postData({ x: click2[0], y: click2[1], isDown: false,
                                     canvasWidth: W, canvasHeight: H });
                    click2DownAt = -1;
                }
                if (drag && dragDone === 0 && elapsed >= clickWhen) {
                    mouse.postData({ x: drag[0], y: drag[1], isDown: true,
                                     canvasWidth: W, canvasHeight: H });
                    dragDone = 1;
                    dragDownAt = elapsed;
                } else if (dragx && dragDone === 0 && elapsed >= clickWhen) {
                    mouse.postData({ x: dragx[0], y: dragx[1], isDown: true,
                                     canvasWidth: W, canvasHeight: H });
                    dragDone = 1;
                    dragDownAt = elapsed;
                } else if (dragx && dragDone === 1 && elapsed - dragDownAt >= 120) {
                    mouse.postData({ x: dragx[0] + dragx[2], y: dragx[1], isDown: true,
                                     canvasWidth: W, canvasHeight: H });
                    dragDone = 2;
                    dragDownAt = elapsed;
                } else if (dragx && dragDone === 2 && !dragHold
                           && elapsed - dragDownAt >= 160) {
                    mouse.postData({ x: dragx[0] + dragx[2], y: dragx[1], isDown: false,
                                     canvasWidth: W, canvasHeight: H });
                    dragDone = 3;
                } else if (drag && dragDone === 1 && elapsed - dragDownAt >= 120) {
                    // The move is a *new* position with the button still down:
                    // that is the half of a drag a click cannot say.
                    mouse.postData({ x: drag[0], y: drag[1] + drag[2], isDown: true,
                                     canvasWidth: W, canvasHeight: H });
                    dragDone = 2;
                    dragDownAt = elapsed;
                } else if (drag && dragDone === 2 && !dragHold
                           && elapsed - dragDownAt >= 160) {
                    mouse.postData({ x: drag[0], y: drag[1] + drag[2], isDown: false,
                                     canvasWidth: W, canvasHeight: H });
                    dragDone = 3;
                }
                if (nextKey < keys.length && elapsed >= keyAt + nextKey * keyGap) {
                    // `Shift+K`: the modifiers go down before the key and come up
                    // after it, because a chord is the only way to reach the
                    // transport's "eight bars" -- one key at a time cannot say
                    // "shift is being held".
                    const parts = keys[nextKey].split("+");
                    const key = parts.pop();
                    heldMods = parts;
                    // A modifier is posted with a key code of its own, because
                    // scratch-vm evicts a key that shares one: `postData` keeps a
                    // `keyCode -> key` map for the numeral-key bug (LLK/scratch-vm
                    // #2271) and drops the previous key whose code matches. Every
                    // tap here carries code 0, so a held `Shift` was un-pressed by
                    // the letter pressed under it and `keyPressed("shift")` never
                    // came true.
                    for (const mod of heldMods) {
                        keyboard.postData({ key: mod, keyCode: 16, isDown: true });
                    }
                    keyboard.postData({ key, keyCode: 0, isDown: true });
                    keyLog.push(`down ${key} @${elapsed.toFixed(0)}`);
                    keyDownAt = elapsed;
                    heldKey = key;
                    nextKey += 1;
                } else if (keyDownAt >= 0 && elapsed - keyDownAt >= keyHold) {
                    keyboard.postData({ key: heldKey, keyCode: 0, isDown: false });
                    keyLog.push(`up ${heldKey} @${elapsed.toFixed(0)}`);
                    for (const mod of heldMods) {
                        keyboard.postData({ key: mod, keyCode: 16, isDown: false });
                    }
                    heldMods = [];
                    heldKey = "";
                    keyDownAt = -1;
                }
                vm.runtime._step();
                steps += 1;
                if (scanMid && String(stageValue(scanDoneVar) || "") === scanDoneValue) break;
                if (!keepMenu && !keepRepeat && steps === 2) {
                    // One pass of the song, so a test that counts notes or waits
                    // for the last bar sees the song it built and not a loop of
                    // it: with the menu held down, core would take the end of
                    // the song as "ask again" and start over. `--repeat` is for
                    // the tests that *want* the second pass -- the arrange
                    // window's replay is a `prepare`, and `Tick.gen` counts it.
                    setStageValue("Player.repeat", 0);
                }
                if (!keepMenu && Number(stageValue("Home.open") || 0) === 1) {
                    setStageValue("Home.open", 0);
                    setStageValue("Set.leave", 0);
                    setStageValue("Set.fade", 0);
                    setStageValue("Set.fadeTo", 0);
                }
                const nowMs = Date.now();
                if (tracePace) {
                    stepGaps.push(nowMs - lastStepAt);
                    lastStepAt = nowMs;
                    const tickNow = Number(stageValue("Tick.tick") || 0);
                    if (tickNow !== lastTick) {
                        tickGaps.push(nowMs - lastTickAt);
                        lastTickAt = nowMs;
                        lastTick = tickNow;
                    }
                }
                // The ask block resolves a promise, and a promise only settles on a
                // microtask -- a tight synchronous loop would never let it.
                await new Promise((resolve) => setImmediate(resolve));
                if (traceLights) {
                    const ends = stageValue("Piano.end") || [];
                    const now = Number(stageValue("Tick.tick") || 0);
                    const running = Number(stageValue("Tick.active") || 0) === 1;
                    const on = [];
                    for (let key = 0; key < ends.length; key++) {
                        const end = Number(ends[key]);
                        if (running && end > 0 && end >= now) on.push(key);
                    }
                    lights.push([now, on]);
                }
                peakVoices = Math.max(peakVoices, Number(stageValue("Player.voices") || 0));
                peakClones = Math.max(peakClones, clones());
                if (steps % fps === 0) {
                    rows.push(
                        `  ${((Date.now() - started) / 1000).toFixed(1)}s  ` +
                        `tick=${stageValue("Tick.tick")}  ` +
                        `voices=${stageValue("Player.voices")}  clones=${clones()}`
                    );
                }
            }
            const wall = (Date.now() - started) / 1000;
            const tick = Number(stageValue("Tick.tick") || 0);
            return {
                seconds: wall,
                steps,
                ticksPerSecond: Number((tick / wall).toFixed(2)),
                peakVoices,
                peakClones,
                finalVoices: Number(stageValue("Player.voices") || 0),
                finalClones: clones(),
                notesPlayed: Number(stageValue("Player.notesPlayed") || 0),
                clonesMade,
                skipped: Number(stageValue("Player.skipped") || 0),
                stillPlaying: Number(stageValue("Tick.active") || 0),
                strokes: pen.strokes,
                // Repaints since the green flag (`Piano.ticks` is the last
                // half-second's count; `Piano.paints` is the whole run's).
                frames: Number(stageValue("Piano.paints") || 0),
                // The number that decides whether a screen is drawable: a pen
                // layer has no partial update, so a frame costs what its whole
                // picture costs, and the renderer stamps every stroke.
                strokesPerFrame: Math.round(pen.strokes / Math.max(1, Number(stageValue("Piano.paints") || 1))),
                clears: pen.clears,
                pace: tracePace ? { tick: summary(tickGaps), step: summary(stepGaps) } : null,
                // What the project measured and what it derived from it.
                screen: {
                    w: Number(stageValue("Screen.w") || 0),
                    h: Number(stageValue("Screen.h") || 0),
                    sx: Number(stageValue("Screen.sx") || 0),
                    sy: Number(stageValue("Screen.sy") || 0),
                    ui: Number(stageValue("Screen.ui") || 0),
                oy: Number(stageValue("Screen.oy") || 0),
                    measured: Number(stageValue("Screen.measured") || 0),
                    fov: Number(stageValue("Piano.fov") || 0)
                },
                settings: settingsState(),
                hud: hudState(),
                pitch: [...pitchTrace.entries()].sort((a, b) => a[0] - b[0]),
                // parameter -> [[voice, [distinct values in order]], ...]
                plays: [...playTrace.entries()].sort((a, b) => a[0] - b[0]),
                sounds: [...soundTrace.entries()].sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
                mix: [...mixTrace.entries()].map(([name, perVoice]) => [
                    name,
                    [...perVoice.entries()].sort((a, b) => a[0] - b[0])
                ]),
                lights,
                instruments,
                rows
            };
        };

        const runs = [await runOnce()];
        if (twice) {
            // The red button: every thread gone, the pen layer left as it was.
            vm.runtime.stopAll();
            for (let i = 0; i < 3; i++) {
                vm.runtime._step();
                await new Promise((resolve) => setImmediate(resolve));
            }
            runs.push(await runOnce());
        }
        const first = runs[0];
        const { rows } = first;
        const wall = first.seconds;
        const steps = first.steps;
        const peakVoices = Math.max(...runs.map((run) => run.peakVoices));
        const peakClones = Math.max(...runs.map((run) => run.peakClones));
        const tick = first.ticksPerSecond * wall;
        const result = {
            project: path.basename(project),
            fps,
            seconds: wall,
            steps,
            ticks: tick,
            ticksPerSecond: first.ticksPerSecond,
            peakVoices,
            peakClones,
            finalVoices: first.finalVoices,
            finalClones: first.finalClones,
            notesPlayed: first.notesPlayed,
            clonesMade: first.clonesMade,
            primitiveCalls,
            skipped: first.skipped,
            stillPlaying: first.stillPlaying,
            strokes: runs.map((run) => run.strokes),
            frames: runs.map((run) => run.frames),
            strokesPerFrame: runs.map((run) => run.strokesPerFrame),
            pace: runs.map((run) => run.pace),
            clears: runs.map((run) => run.clears),
            screen: runs.map((run) => run.screen),
            settings: runs.map((run) => run.settings),
            hud: runs.map((run) => run.hud)
        };
        if (scanMid && scanResource && scanManifest) {
            // The loader's output is the lists, not a hex string. Decode the
            // same stream the stub answers `touching color?` from and compare
            // every list cell; the manifest carries the plan the JSW used.
            const lists = [];
            let allMatch = true;
            for (const table of scanManifest.tables) {
                const want = [];
                let off = table.offset;
                for (let i = 0; i < table.count; i += 1) {
                    if (table.kind === 0) {
                        let v = 0;
                        for (let k = 0; k < table.width; k += 1) v = v * 256 + scanData[off++];
                        if (table.signed) {
                            const lim = 2 ** (8 * table.width - 1);
                            if (v >= lim) v -= 2 ** (8 * table.width);
                        }
                        if (table.scale !== 1) v /= table.scale;
                        want.push(v);
                    } else {
                        const n = scanData[off] * 256 + scanData[off + 1];
                        off += 2;
                        let text = "";
                        for (let k = 0; k < n; k += 1) text += String.fromCharCode(scanData[off++]);
                        want.push(text);
                    }
                }
                const got = stageValue(table.list);
                const ok = Array.isArray(got) && got.length === want.length
                    && want.every((v, i) => (typeof v === "string"
                        ? String(got[i]) === v : Number(got[i]) === v));
                if (!ok) allMatch = false;
                lists.push({ list: table.list, count: Array.isArray(got) ? got.length : -1,
                             want: want.length, match: ok });
            }
            result.scan = {
                file: path.basename(scanMid),
                bytes: scanData.length,
                chunks: Math.ceil(scanData.length / SCAN_CAP),
                match: allMatch,
                lists,
                done: String(stageValue(scanDoneVar) || ""),
                chunk: Number(stageValue(scanChunkVar) || 0),
                read: Number(stageValue("Load.resRead") || 0)
            };
            if (!allMatch) process.exitCode = 1;
        } else if (scanMid) {
            const got = String(stageValue("Load.hex") || "");
            const want = scanData.toString("hex");
            result.scan = {
                file: path.basename(scanMid),
                bytes: scanData.length,
                chunks: Math.ceil(scanData.length / SCAN_CAP),
                hex: got.length,
                match: got === want,
                done: String(stageValue(scanDoneVar) || ""),
                chunk: Number(stageValue(scanChunkVar) || 0),
                read: Number(stageValue("Load.read") || 0),
                first: got.slice(0, 64),
                wantFirst: want.slice(0, 64)
            };
            if (!result.scan.match) process.exitCode = 1;
        }
        if (tracePitch) result.pitch = runs.map((run) => run.pitch);
        if (traceMix) result.mix = runs.map((run) => run.mix);
        if (tracePlays) result.plays = runs.map((run) => run.plays);
        if (traceSounds) result.sounds = runs.map((run) => run.sounds);
        if (dumps.length) {
            result.dump = {};
            for (const name of dumps) result.dump[name] = stageValue(name);
        }
        if (traceLights) result.lights = runs.map((run) => run.lights);
        result.instruments = [...new Set(runs[0].instruments)].sort((a, b) => a - b);
        result.keys = keyLog;
        if (varNames.length) {
            // `A,B,C[1],D[1..4]`: a list's cell, or a slice of them, beside the
            // plain values. Reading a list through the Stage object keeps the
            // probe from needing a block for every diagnostic.
            result.vars = Object.fromEntries(varNames.map((name) => {
                const m = name.match(/^(.*)\[(\d+)(?:\.\.(\d+))?\]$/);
                if (!m) return [name, anyValue(name)];
                const list = anyValue(m[1]);
                if (!Array.isArray(list)) return [name, "not a list"];
                const from = Number(m[2]);
                const to = m[3] ? Number(m[3]) : from;
                const cells = list.slice(Math.max(0, from - 1), to);
                return [name, to > from ? cells : cells[0]];
            }));
        }
        if (hudLines.length) result.screen = hudLines.map((lineY) => textOf(lineY));

        if (strokeHist) {
            // Two rows per band: a character per cell, scaled by the busiest one,
            // so the shape of the cost is visible at a glance.
            const peak = Math.max(...strokeHist);
            const shade = " .:-=+#@";
            const lines = [];
            for (let gy = 0; gy < 18; gy += 1) {
                let line = "";
                for (let gx = 0; gx < 24; gx += 1) {
                    const v = strokeHist[gy * 24 + gx] / Math.max(1, peak);
                    line += shade[Math.min(shade.length - 1, Math.round(v * (shade.length - 1)))];
                }
                lines.push(line);
            }
            console.log(`stroke heat map (peak ${peak}):`);
            console.log(lines.join("\n"));
        }
        if (json) {
            console.log(JSON.stringify(result));
            process.exit(result.scan && !result.scan.match ? 1 : 0);
        }
        if (art && crop) console.log(cropText());
        else if (art) console.log(artText());
        // The lines read back as text, both for a human and for a test: this is
        // the only assertion that can be made about *what the block says*, as
        // opposed to which variables it was built from.
        const readLines = hudLines.map((lineY) => textOf(lineY));
        if (hudLines.length) {
            hudLines.forEach((lineY, i) => console.log(`y=${lineY}: ${readLines[i]}`));
        }
        console.log(`${path.basename(project)}  ${fps} fps  ${seconds} s  (${steps} steps)`);
        console.log(rows.join("\n"));
        if (result.scan) {
            console.log(`  scan ${result.scan.match ? "OK" : "MISMATCH"}  ` +
                        `${result.scan.read}/${result.scan.bytes} bytes read  ` +
                        `${result.scan.hex} hex digits  line1=${result.scan.done}`);
            if (!result.scan.match) {
                console.log(`    got  ${result.scan.first}`);
                console.log(`    want ${result.scan.wantFirst}`);
            }
        }
        console.log(`  ticks/s ${result.ticksPerSecond}   cursor ${stageValue("Player.cursor")}   active ${result.stillPlaying}`);
        console.log(`  voices peak ${peakVoices}, now ${result.finalVoices}   ` +
                    `clones peak ${peakClones}, now ${result.finalClones}   ` +
                    `notes ${result.notesPlayed}`);
        process.exit(result.scan && !result.scan.match ? 1 : 0);
    });
}

main().catch((error) => {
    console.error(error && error.stack);
    process.exit(1);
});
