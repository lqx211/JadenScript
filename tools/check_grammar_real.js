#!/usr/bin/env node
// Tokenises the committed TextMate grammar with the real vscode-textmate +
// Oniguruma engine, the way VS Code does. The Python test suite has to stand in
// for TextMate with a regex approximation; this is the ground truth for rule
// ordering and for scopes TextMate only assigns by capture group.
//
//   npm install            # once, at the repo root
//   node tools/check_grammar_real.js [file.jsw ...]
//
// Exits non-zero when an expectation fails, so it can gate a release.

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const GRAMMAR = path.join(ROOT, 'vscode-jsw/syntaxes/jsw.tmLanguage.json');

let vsctm, onig;
try {
  vsctm = require(path.join(ROOT, 'node_modules/vscode-textmate'));
  onig = require(path.join(ROOT, 'node_modules/vscode-oniguruma'));
} catch {
  console.error('skip: npm install vscode-textmate vscode-oniguruma (see README)');
  process.exit(0);
}

// token -> the innermost scope it must end up with.
const EXPECT = [
  ['#enable_feature<canvas>;', '#enable_feature', 'keyword.other.directive.jsw'],
  ['#ifdef TURBOWARP', '#ifdef', 'keyword.other.directive.jsw'],
  ['#ifdef TURBOWARP', 'TURBOWARP', 'entity.name.tag.jsw'],
  ['#endif', '#endif', 'keyword.other.directive.jsw'],
  ['#else', '#else', 'keyword.other.directive.jsw'],
  ['#define TRACE', 'TRACE', 'entity.name.tag.jsw'],
  // `return` takes an operand since custom reporters exist; the operand is an
  // ordinary expression, and a bare `return;` is still `stop this script`.
  ['        if (n < 2) { return n; }', 'return', 'keyword.control.jsw'],
  ['        return fib(n - 1) + fib(n - 2);', 'return', 'keyword.control.jsw'],
  ['        return fib(n - 1) + fib(n - 2);', 'fib', 'entity.name.function.call.jsw'],
  ['        return join("a", b);', 'join', 'support.function.builtin.jsw'],
  ['        return;', 'return', 'keyword.control.jsw'],
  // Not a language operator: the ternary is ``a if c else b``.
  ['x = (a ? b : c);', '?', 'invalid.illegal.no-ternary.jsw'],
  ['#enable_feature<canvas>;', 'canvas', 'entity.name.tag.jsw'],
  ['import "assets/x.svg" as "img loader";', '"assets/x.svg"', 'string.quoted.jsw'],
  ['import "assets/x.svg" as "img loader";', 'as', 'keyword.control.import.jsw'],
  ['import "assets/x.svg" as "img loader";', '"img loader"', 'entity.name.namespace.jsw'],
  ['import "assets/x.svg" as notes;', 'notes', 'entity.name.namespace.jsw'],
  // A sprite may be named a quote, so the alias keeps its escapes: without
  // them the trailing quote opened a string region for the rest of the file.
  ['import "a.svg" as "\\"";', '"\\""', 'entity.name.namespace.jsw'],
  ['x = "a" +\\', '\\', 'constant.character.escape.line-continuation.jsw'],
  ['Empty: name="Empty", x=36, y=28;', 'Empty', 'entity.name.type.class.jsw'],
  ['stage: costume=0, volume=100;', 'stage', 'keyword.declaration.stage.jsw'],
  ['class Empty {', 'Empty', 'entity.name.type.class.jsw'],
  ['    public void Stage.tick() {', 'Stage.tick', 'entity.name.function.jsw'],
  ['    metadata Stage.tick pos 539,64;', 'metadata', 'keyword.declaration.jsw'],
  ['    metadata Stage.tick pos 539,64;', '539', 'constant.numeric.jsw'],
  ['any value = 0x1d40;', 'any', 'constant.language.jsw'],
  ['any value = 0x1d40;', '0x1d40', 'constant.numeric.hex.jsw'],
  ['Global.frameIndex += 1;', 'Global', 'support.class.jsw'],
  ['Global.frameIndex += 1;', 'frameIndex', 'variable.other.property.jsw'],
  ['Sensing.keyPressed(128);', 'Sensing', 'support.class.builtin.jsw'],
  ['Sensing.keyPressed(128);', 'keyPressed', 'entity.name.function.call.jsw'],
  ['if (a && !b) { return; }', '&&', 'keyword.operator.logical.jsw'],
  ['x = f"hi {a}";', 'hi ', 'string.interpolated.jsw'],
  ['x = f"hi {a}";', '{', 'punctuation.section.embedded.begin.jsw'],
  ['stage: costume=0, volume=100;', 'stage', 'keyword.declaration.stage.jsw'],
  ['stage: costume=0, volume=100;', 'costume', 'keyword.other.target-key.jsw'],
  ['stage: costume=0, volume=100;', 'volume', 'keyword.other.target-key.jsw'],
  ['Empty: name="Empty", x=36;', 'name', 'keyword.other.target-key.jsw'],
  ['metadata list Stage.x at 0,0 0x0 hidden;', 'list', 'constant.language.monitor-mode.jsw'],
  ['metadata list Stage.x at 0,0 0x0 hidden;', 'at', 'keyword.other.metadata.jsw'],
  ['metadata list Stage.x at 0,0 0x0 hidden;', 'hidden', 'constant.language.metadata-flag.jsw'],
  ['metadata list Stage.Lyrics.zh at 5,5 0x0 hidden;', 'Stage.Lyrics.zh', 'variable.other.member.jsw'],
  // `metadata monitor|watch|comment|note …` names the statement, and the parser
  // folds case for the modes, so SLIDER really is the slider mode.
  ['metadata monitor Stage.x at 0,0 0x0 shown;', 'monitor', 'keyword.other.metadata-annotation.jsw'],
  ['metadata watch Stage.x at 0,0 0x0 shown;', 'watch', 'keyword.other.metadata-annotation.jsw'],
  ['metadata note Stage at 1,2 3x4: "hi";', 'note', 'keyword.other.metadata-annotation.jsw'],
  ['metadata SLIDER Stage.x at 0,0 0x0 shown;', 'SLIDER', 'constant.language.monitor-mode.jsw'],
  ['metadata note Stage at 1,2 3x4 minimized: "hi";', 'minimized',
   'constant.language.metadata-flag.jsw'],
  ['metadata slider Stage.x at 0,0 0x0 shown range 0..10 discrete;', 'discrete',
   'keyword.other.metadata.jsw'],
  // A bare owner: `metadata note s2 at …` names a sprite, and it used to keep
  // the whole line's meta scope, i.e. read as plain text.
  ['metadata note s2 at 837,443 200x200: "hi";', 's2', 'entity.name.type.class.jsw'],
  ['metadata note Stage at 1,2 3x4: "hi";', 'Stage', 'entity.name.type.class.jsw'],
  // The layout punctuation inside a metadata line.
  ['metadata slider(0,2) Stage.x at 0,0 99x24 shown;', '(', 'punctuation.section.parens.jsw'],
  ['metadata slider(0,2) Stage.x at 0,0 99x24 shown;', ',', 'punctuation.separator.jsw'],
  ['metadata slider Stage.x at 0,0 shown range 0..2 discrete;', '..', 'keyword.operator.range.jsw'],
  ['metadata note Stage at 1,2 3x4: "hi";', ':', 'punctuation.separator.jsw'],
  ['metadata note Stage at 1,2 200x200: "hi";', 'x', 'punctuation.separator.dimension.jsw'],
  // `metadata note "obj loader".tip at …` - the decompiler quotes a name with
  // a space in it, and the member after the dot is still a member.
  ['metadata note "obj loader".tip at 0,0 1x1: "x";', 'tip', 'variable.other.member.jsw'],
  ['metadata note "obj loader".tip at 0,0 1x1: "x";', '.', 'punctuation.accessor.jsw'],
  // `metadata watch … id="…" mode=default` - the two keys only that spelling has.
  ['metadata watch Stage.sensing_timer id="x" mode=default at 0,0 0x0 hidden;', 'id',
   'keyword.other.target-key.jsw'],
  ['metadata watch Stage.sensing_timer id="x" mode=default at 0,0 0x0 hidden;', 'mode',
   'keyword.other.target-key.jsw'],
  // A negative coordinate is one number.
  ['metadata greenFlag pos -2,1259;', '-2', 'constant.numeric.jsw'],
  ['s4: name="s4", x=-240;', '-240', 'constant.numeric.jsw'],
  // `video=on` was the one line where `=` was not an assignment: the
  // key=value rule matched it without capturing the equals.
  ['stage: video=on;', '=', 'keyword.operator.assignment.jsw'],
  ['Metadata: name="m", rotation=all;', '=', 'keyword.operator.assignment.jsw'],
  // The parameters of a My Block.
  ['    private void slide(start, steps) {', 'start', 'variable.parameter.jsw'],
  ['    private void slide(start, steps) {', 'steps', 'variable.parameter.jsw'],
  ['    private void slide(start, steps) {', 'slide', 'entity.name.function.jsw'],
  // `loose` is not control flow.
  ['        loose { Looks.show(); }', 'loose', 'keyword.other.loose.jsw'],
  // A hook menu is a menu, not prose.
  ['    public void f() { // hook: when [timer] > 2', 'timer', 'constant.language.hook-menu.jsw'],
  ['    public void f() { // hook: when tilted [front]', 'front', 'constant.language.hook-menu.jsw'],
  // The %-placeholders of a proccode label.
  ['    private void f(a, b) { // proccode draw %s %s', '%s', 'variable.parameter.proccode.jsw'],
  // `for i in 1..n` - the bound is not a property of `1.`
  ['for i in 1..n {', 'n', 'variable.other.jsw'],
  // The x of a monitor size is a separator, not a variable called x.
  ['x = 352x212;', 'x', 'punctuation.separator.dimension.jsw'],
  // Typed values: only a value right after its own key, so `all` stays a plain
  // identifier everywhere else.
  ['Sprite: name="x", rotation=all;', 'all', 'constant.language.rotation-style.jsw'],
  ['Sprite: name="x", rotation="all";', 'all', 'string.quoted.double.jsw'],
  ['stage: video=on-flipped;', 'on-flipped', 'constant.language.video-state.jsw'],
  ['Sprite: name="x", show=1;', '1', 'constant.language.metadata-flag.jsw'],
  // The comment spelling carries the same keys and values.
  ['// Sprite: main (12,34) size=100 ns=Np', 'size', 'keyword.other.target-key.jsw'],
  ['// Sprite: main (12,34) size=100 ns=Np', 'Sprite:', 'keyword.control.directive.jsw'],
  ['// Stage: costume=0, tempo=120;', 'tempo', 'keyword.other.target-key.jsw'],
  // keySim: the key argument is a name, not prose
  ['        keySim.press("space", 0.2);', '"space"', 'string.quoted.keysim-key.jsw'],
  ['        keySim.hold("up arrow");', '"up arrow"', 'string.quoted.keysim-key.jsw'],
  ['        keySim.press("space", 0.2);', '.', 'punctuation.accessor.jsw'],
  ['        Looks.say("space");', 'space', 'string.quoted.double.jsw'],
  // calls: a custom block, an extension method, and a declaration
  ['        playNote(60);', 'playNote', 'entity.name.function.call.jsw'],
  ['        LogStatic("x");', 'LogStatic', 'entity.name.function.call.jsw'],
  ['        _q5(320, 75);', '_q5', 'entity.name.function.call.jsw'],
  ['        Pen.setPenSize(2);', 'setPenSize', 'entity.name.function.call.jsw'],
  ['        Looks.say(join("a", "b"));', 'join', 'support.function.builtin.jsw'],
  ['        n = lengthOf(x);', 'lengthOf', 'support.function.builtin.jsw'],
  ['#enable_feature<doObfuscation>;', 'doObfuscation', 'constant.language.feature.jsw'],
  ['            case _ {', '_', 'variable.other.jsw'],
  ['public void hello() {', 'hello', 'entity.name.function.jsw'],
  ['        switch op_1 {', 'switch', 'keyword.control.jsw'],
  ['            case 0 {', 'case', 'keyword.control.jsw'],
  ['            case _ {', 'case', 'keyword.control.jsw'],
  ['    import', 'import', 'keyword.control.import.jsw'],
  ['    import "a.jsa" as b;', 'import', 'keyword.control.import.jsw'],
  ['    import "a.jsa" as b;', 'as', 'keyword.control.import.jsw'],
  ['        x = items[2];', 'items', 'variable.other.jsw'],
  // micro:bit: the namespace, and a menu value written as a constant
  ['        microbit.displayText("hi");', 'microbit', 'support.class.builtin.jsw'],
  ['        microbit.displayText("hi");', 'displayText', 'support.function.extension.jsw'],
  ['        microbit.isButtonPressed(microbit.buttonA);', 'buttonA', 'constant.language.microbit.jsw'],
  ['        Looks.say(microbit.tiltAngle(microbit.front));', 'front', 'constant.language.microbit.jsw'],
  // gtm: a lowercase extension namespace, and its members
  ['        gtm.load("https://teachablemachine.withgoogle.com/models/x/");', 'gtm', 'support.class.builtin.jsw'],
  ['        gtm.load("https://teachablemachine.withgoogle.com/models/x/");', 'load', 'support.function.extension.jsw'],
  ['        if (gtm.isLabel("Cat")) { }', 'isLabel', 'support.function.extension.jsw'],  ['        _c = gtm.confidence("Cat");', 'confidence', 'support.function.extension.jsw'],
  ['        gtm.updateInterval(0.05);', 'updateInterval', 'support.function.extension.jsw'],
  ['        gtm.setUpdateInterval(0.05);', 'setUpdateInterval', 'support.function.extension.jsw'],
  ['        Looks.say(gtm.classify());', 'classify', 'support.function.extension.jsw'],
  // keySim: an extension whose block names are verbs
  ['        keySim.press("space", 0.2);', 'keySim', 'support.class.builtin.jsw'],
  ['        keySim.press("space", 0.2);', 'press', 'support.function.extension.jsw'],
  ['        keySim.clickLeft(-100, 20);', 'clickLeft', 'support.function.extension.jsw'],
  ['        keySim.moveTo(0, 0);', 'moveTo', 'support.function.extension.jsw'],
  // pishi: coloured even though a build has to enable the feature
  ['        Arduino.digitalWrite(13);', 'Arduino', 'support.class.builtin.jsw'],
  ['        Arduino.digitalWrite(13);', 'digitalWrite', 'support.function.extension.jsw'],
  ['        _p = Facemesh.getX(1);', 'getX', 'support.function.extension.jsw'],
  ['        GoogleTeachableMachine.setImageModelUrl("x");', 'setImageModelUrl', 'support.function.extension.jsw'],
  ['    public void playNote(n) {', 'playNote', 'entity.name.function.jsw'],
  ['        if (x) { y = 1; }', 'if', 'keyword.control.jsw'],
  ['    public c_en = "hi";', 'c_en', 'variable.other.readwrite.jsw'],
  ['    cloud score = 0;', 'cloud', 'storage.modifier.jsw'],
  ['    cloud score = 0;', 'score', 'variable.other.readwrite.jsw'],
  ['    public void start() {', 'void', 'storage.type.jsw'],
  ['    public Player.tick() {', 'Player', 'support.class.jsw'],
  ['    private _i;', '_i', 'variable.other.temp.jsw'],
  ['    import "a.svg" as a; // costume centerx=0 res=1', 'costume', 'keyword.other.annotation.jsw'],
  ['    import "a.svg" as a; // costume centerx=0 res=1', 'centerx', 'variable.parameter.annotation.jsw'],
  ['    import "a.wav" as b; // sound rate=48000 samples=8225', 'sound', 'keyword.other.annotation.jsw'],
  ['    import "a.wav" as b; // sound rate=48000 samples=8225', 'samples', 'variable.parameter.annotation.jsw'],
  ['if (a == b) { }', '==', 'keyword.operator.comparison.jsw'],
  // A receiver that is not a namespace keeps its own colour, and the dot is an
  // accessor rather than unscoped text.
  ['        log.clear();', 'log', 'variable.other.object.jsw'],
  ['        log.clear();', '.', 'punctuation.accessor.jsw'],
  ['        obj.mu();', 'obj', 'variable.other.object.jsw'],
  ['        q = a.b;', 'b', 'variable.other.property.jsw'],
  // A method after a dot is a call, even when the name is a builtin or a
  // reserved word.
  ['        lst.delete(1);', 'delete', 'entity.name.function.call.jsw'],
  ['        lst.length();', 'length', 'entity.name.function.call.jsw'],
  ['for i in 0..3 {', 'i', 'variable.other.loop.jsw'],
  ['for i in 0..3 {', 'in', 'keyword.control.jsw'],
  ['for i in 0..3 {', '..', 'keyword.operator.range.jsw'],
  ['for Synth.counter in 1..n {', 'Synth.counter', 'variable.other.loop.jsw'],
  ['// proccode move camera %s', 'proccode', 'keyword.control.directive.jsw'],
  // Annotations that say the rebuild could not carry something.
  ['private void f() { // undefined', 'undefined', 'keyword.control.directive.jsw'],
  ['    // unsupported block: motion_x', 'unsupported', 'keyword.control.directive.jsw'],
  ['    // temp variables (lmsTempVars2)', 'temp variables', 'keyword.control.directive.jsw'],
];

// A scope that must not appear anywhere on the line.
const REJECT = [
  // A ``case`` label must not be mistaken for a target declaration.
  ['case foo:', 'entity.name.type.class.jsw'],
  // A list method is not the reserved word ``delete``.
  ['        lst.delete(1);', 'invalid.illegal.reserved.jsw'],
  // ``lst.length()`` is the list's method, not the ``lengthOf`` builtin.
  ['        lst.length();', 'support.function.builtin.jsw'],
  // ``==`` is one comparison, not two assignments.
  ['if (a == b) { }', 'keyword.operator.assignment.jsw'],
  // ``in`` is real syntax now, so it must not be flagged as a reserved word.
  ['for i in 0..3 {', 'invalid.illegal.reserved.jsw'],
  // A parameter is not the plain identifier it reads as elsewhere.
  ['    private void slide(start, steps) {', 'variable.other.jsw'],
  // A hook menu word outside `[ ]` is an ordinary name.
  ['    x = timer;', 'constant.language.hook-menu.jsw'],
];

(async () => {
  await onig.loadWASM(
    fs.readFileSync(path.join(ROOT, 'node_modules/vscode-oniguruma/release/onig.wasm')).buffer,
  );
  const registry = new vsctm.Registry({
    onigLib: Promise.resolve({
      createOnigScanner: (sources) => new onig.OnigScanner(sources),
      createOnigString: (s) => new onig.OnigString(s),
    }),
    loadGrammar: async () => JSON.parse(fs.readFileSync(GRAMMAR, 'utf8')),
  });
  const grammar = await registry.loadGrammar('source.jsw');

  let failed = 0;
  for (const [line, token, scope] of EXPECT) {
    const row = grammar.tokenizeLine(line, vsctm.INITIAL);
    const hits = row.tokens
      .filter((t) => line.slice(t.startIndex, t.endIndex) === token)
      .flatMap((t) => t.scopes);
    if (!hits.includes(scope)) {
      failed++;
      console.error(`FAIL ${JSON.stringify(token)} in ${JSON.stringify(line)}`);
      console.error(`     want ${scope}`);
      console.error(`     got  ${[...new Set(hits)].join(', ') || '(unscoped)'}`);
    }
  }

  for (const [line, forbidden] of REJECT) {
    const row = grammar.tokenizeLine(line, vsctm.INITIAL);
    const seen = row.tokens.flatMap((t) => t.scopes);
    if (seen.includes(forbidden)) {
      failed++;
      console.error(`FAIL ${JSON.stringify(line)} must not contain ${forbidden}`);
    }
  }

  for (const file of process.argv.slice(2)) {
    const lines = fs.readFileSync(file, 'utf8').split('\n');
    // The rule stack carries from line to line, the way VS Code does it: a
    // block comment or a multi-line f-string is one region, so only this way
    // does the dump show what the editor really paints.
    let stack = vsctm.INITIAL;
    lines.forEach((line, i) => {
      const row = grammar.tokenizeLine(line, stack);
      stack = row.ruleStack;
      const parts = row.tokens.map(
        (t) => `${JSON.stringify(line.slice(t.startIndex, t.endIndex))}=${t.scopes.at(-1)}`,
      );
      console.log(`${String(i + 1).padStart(4)} ${parts.join(' ')}`);
    });
  }

  if (failed) {
    console.error(`\n${failed} of ${EXPECT.length + REJECT.length} expectations failed`);
    process.exit(1);
  }
  console.log(`ok: ${EXPECT.length + REJECT.length} scopes match real TextMate tokenisation`);
})();
