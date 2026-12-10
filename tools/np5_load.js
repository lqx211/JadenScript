#!/usr/bin/env node
// Answer the project's song box with a hex MIDI and report what the parse made
// of it. The oracle is `tools/midi_to_fl2.py`, which does the same job offline.
//
//   node tools/np5_load.js build/np5-plain.sb3 song.hex --json
//
// A build with `doObfuscation` has no names to read, so this needs a plain one
// and says so if it is handed a hidden project.
process.env.LOG_LEVEL = "error";

const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..");
const VirtualMachine = require(path.join(ROOT, "scratch-vm-develop", "src", "index.js"));

const HEADLESS_RENDERER = {
    _skin: 1,
    createPenSkin () { return this._skin; },
    createDrawable () { return 1; },
    markDrawableAsNoninteractive () {},
    updateDrawableSkinId () {},
    penClear () {}, penPoint () {}, penLine () {}, penStamp () {},
    createDrawableGroup () { return 0; },
    destroyDrawable () {},
    updateDrawableVisible () {}, updateDrawablePosition () {},
    updateDrawableDirectionScale () {}, updateDrawableEffect () {},
    updateDrawableRotationCenter () {}, updateDrawableScale () {},
    setDrawableOrder () {}, draw () {},
};

function main () {
    const args = process.argv.slice(2);
    const project = args[0];
    const hexFile = args[1];
    const wantJson = args.includes("--json");
    const at = args.indexOf("--seconds");
    const seconds = at > 0 ? Number(args[at + 1]) : 3;
    // `--filter N`: the FILTER setting before the green flag, so a test can
    // compare what OFF / AUDIO / FULL leave in the picture and the score.
    const filtAt = args.indexOf("--filter");
    const filter = filtAt > 0 ? Number(args[filtAt + 1]) : null;
    // `--refilter`: after the parse, touch FILTER and let the loader rebuild the
    // note table, then report the count again. Pre-calculate records its verdict
    // in the event stream precisely so that this rebuild keeps it; a test that
    // never rebuilds cannot tell a permanent drop from one the table remembers.
    const refilterProbe = args.includes("--refilter");
    // `--var Player.blackNotes=50` (repeatable): any Stage variable before the
    // green flag, so a test can put the player in a mode a hundred thousand
    // notes would otherwise be needed for.
    const overrides = [];
    for (let i = 0; i < args.length; i += 1) {
        if (args[i] === "--var" && args[i + 1]) {
            const [name, value] = args[i + 1].split("=");
            overrides.push([name, Number(value)]);
        }
    }
    // `--dump Name` (repeatable): the value of any Stage variable or list, in
    // the JSON. The report above covers what a *song* looks like; this is for
    // the state behind it -- the parser's pedal table, the loader's hold list --
    // when a test needs to see why the song came out the way it did.
    const dumps = [];
    for (let i = 0; i < args.length; i += 1) {
        if (args[i] === "--dump" && args[i + 1]) dumps.push(args[i + 1]);
    }
    const answer = hexFile ? fs.readFileSync(hexFile, "utf8").trim() : "";

    const vm = new VirtualMachine();
    vm.runtime.currentStepTime = 1000 / 30;
    global.document = { hidden: false };

    const stage = () => vm.runtime.getTargetForStage();
    const value = (name) => {
        for (const item of Object.values(stage().variables)) {
            if (item.name === name) return item.value;
        }
        return undefined;
    };
    const list = (name) => {
        for (const item of Object.values(stage().variables)) {
            if (item.name === name && item.type === "list") return item.value;
        }
        return [];
    };

    // `--mode N`: how to answer the black-MIDI filter page -- 0 keep everything,
    // 1 decoration, 2 also the notes it cannot sound. The page is a page, not an
    // input box, so this drives the same two variables its `Enter` writes and
    // starts the pass the same broadcast does; a test that wants the cursor and
    // the keys is `test_np5_player`'s (see `np5_probe.js`).
    const modeAt = args.indexOf("--mode");
    const filterMode = modeAt > 0 ? Number(args[modeAt + 1]) : 1;
    // The ask block is a promise, so the answer has to be given as soon as the
    // box appears and the loop has to let microtasks run.
    vm.runtime.on("QUESTION", () => vm.runtime.emit("ANSWER", answer));

    return vm.loadProject(fs.readFileSync(project)).then(async () => {
        vm.runtime.renderer = HEADLESS_RENDERER;
        if (value("Load.mode") === undefined) {
            console.error(`${path.basename(project)}: no Load.mode on the Stage -- ` +
                          "an obfuscated build has no names to read; load a plain one");
            process.exit(2);
        }
        const setVar = (name, value) => {
            for (const item of Object.values(stage().variables)) {
                if (item.name === name) item.value = value;
            }
        };
        if (filter !== null) setVar("Player.filter", filter);
        for (const [name, value] of overrides) setVar(name, value);
        vm.greenFlag();
        const started = Date.now();
        let steps = 0;
        let asked = false;
        let played = false;
        let peakVoices = 0;
        // Pre-calculate writes its verdict into the event stream, so the note
        // table it rebuilt has to survive FILTER being touched afterwards. The
        // harness forces that rebuild once the parse is over and reports what
        // the table held before and after -- the two are the same number when
        // the drop is permanent and differ when it is not.
        let refiltered = 0;
        let notesAfterRefilter = null;
        let answered = false;
        while (Date.now() - started < seconds * 1000) {
            vm.runtime._step();
            steps += 1;
            // The player opens on its menu, and this harness is about what a
            // *paste* turns into. So the loader is asked for its box directly --
            // which is the one thing "Load MIDI" does -- and the menu is held
            // down until the parse is over, the way a reader loads a song and
            // *then* presses Start Playing. The order matters: `prepare` reads
            // the lists the loader has written, so dismissing the menu first
            // would start the clock on the song that was there before.
            if (!asked && steps > 2) {
                asked = true;
                vm.runtime.startHats(
                    "event_whenbroadcastreceived", { BROADCAST_OPTION: "Music.load" });
            }
            // The filter page, answered the way its Enter answers it.
            if (!answered && Number(value("Load.needChoice") || 0) === 1) {
                answered = true;
                setVar("Player.filterMode", filterMode);
                setVar("Load.needChoice", 0);
                if (filterMode > 0) {
                    setVar("Load.busy", 1);
                    vm.runtime.startHats(
                        "event_whenbroadcastreceived", { BROADCAST_OPTION: "Music.filter" });
                }
            }
            if (refilterProbe && asked && steps > 4 &&
                Number(value("Load.busy") || 0) === 0 &&
                Number(value("Home.open") || 0) === 1) {
                // A broadcast is queued, so the rebuild lands a step or two
                // later: the count is read once it has had time to.
                if (refiltered === 0) {
                    setVar("Player.filter", filter === 1 ? 0 : 1);
                    vm.runtime.startHats(
                        "event_whenbroadcastreceived", { BROADCAST_OPTION: "Music.refilter" });
                }
                refiltered += 1;
                if (refiltered > 3) {
                    notesAfterRefilter = Number(value("Song.notes") || 0);
                    setVar("Home.open", 0);
                }
            } else if (asked && steps > 4 && Number(value("Load.busy") || 0) === 0 &&
                       Number(value("Home.open") || 0) === 1) {
                setVar("Home.open", 0);
            }
            await new Promise((resolve) => setImmediate(resolve));
            peakVoices = Math.max(peakVoices, Number(value("Player.voices") || 0));
            // The song has been played out: not "the clock has not started
            // yet", which is what a menu with nothing happening looks like.
            if (Number(value("Tick.active") || 0) === 1) played = true;
            if (played && Number(value("Tick.active") || 0) === 0 &&
                Number(value("Load.error") || 0) === 0) {
                break;
            }
        }
        const result = {
            mode: Number(value("Load.mode") || 0),
            error: Number(value("Load.error") || 0),
            bytes: Number(value("Load.bytes") || 0),
            ppq: Number(value("Load.ppq") || 0),
            ticks: Number(value("Load.ticks") || 0),
            tempo: Number(value("Load.tempo") || 0),
            songTicks: Number(value("Song.ticks") || 0),
            songNotes: Number(value("Song.notes") || 0),
            played: Number(value("Player.notesPlayed") || 0),
            skipped: Number(value("Player.skipped") || 0),
            filter: Number(value("Player.filter") || 0),
            black: Number(value("Player.black") || 0),
            ms: Number(value("Load.ms") || 0),
            precalc: Number(value("Load.precalc") || 0),
            filterMode: Number(value("Player.filterMode") || 0),
            dropped: Number(value("Load.dropped") || 0),
            pruned: Number(value("Load.pruned") || 0),
            notesAfterRefilter,
            // What the debug block shows about the file: its name, its size, and
            // the lyrics the parse found. A paste has no size on disk, so `kb`
            // is the decoded length -- which is the same number for the same
            // file, whichever way it arrived.
            title: String(value("Song.title") ?? ""),
            kb: Number(value("Song.kb") || 0),
            lyricCount: Number(value("Song.lyricCount") || 0),
            lyricTick: Number(value("Load.mode") || 0) === 1 ? list("Song.LyricTick") : [],
            lyricText: Number(value("Load.mode") || 0) === 1 ? list("Song.LyricText") : [],
            steps,
            peakVoices,
            // Only the parsed song is compared; the built-in one is a hundred
            // thousand events and dumping it would be pure noise.
            ev: Number(value("Load.mode") || 0) === 1 ? {
                tick: list("Player.EvTick"), kind: list("Player.EvKind"),
                chan: list("Player.EvChan"), a: list("Player.EvA"),
                b: list("Player.EvB"), voice: list("Player.EvVoice"),
                len: list("Player.EvLen"), trk: list("Player.EvTrk"),
                filt: list("Player.EvFilt"),
                sprite: list("Player.EvSprite"), slot: list("Player.EvSlot"),
                semis: list("Player.EvSemis"),
            } : null,
            note: Number(value("Load.mode") || 0) === 1 ? {
                tick: list("Note.tick"), len: list("Note.len"),
                key: list("Note.key"), trk: list("Note.trk"),
            } : null,
        };
        if (dumps.length) {
            result.dump = {};
            for (const name of dumps) {
                const listValue = list(name);
                result.dump[name] = listValue.length ? listValue : value(name);
            }
        }
        if (wantJson) {
            console.log(JSON.stringify(result));
        } else {
            const events = result.ev ? result.ev.kind.length : 0;
            const notes = result.note ? result.note.tick.length : 0;
            console.log(`${path.basename(project)}: mode ${result.mode} error ${result.error} ` +
                        `${result.bytes} bytes, ${events} events, ${notes} notes, ` +
                        `${result.played} played, ${result.ticks} ticks at ${result.tempo} BPM`);
        }
        // `process.exit` would drop a pending write on a pipe, and the parsed
        // song is bigger than the buffer.
        process.exitCode = 0;
        return;
    });
}

main().catch((error) => {
    process.stderr.write(String(error && error.stack) + "\n");
    process.exit(1);
});
