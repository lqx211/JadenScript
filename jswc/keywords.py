"""Single source of truth for JadenScript's vocabulary.

Both the lexer and the VS Code TextMate grammar generator import this module,
so a keyword can never drift between the compiler and the editor.
"""

from __future__ import annotations

# Keywords the v0 parser understands.
KEYWORDS: frozenset[str] = frozenset(
    {
        "class",
        "stage",
        "loose",
        "void",
        "public",
        "private",
        "cloud",
        "if",
        "elif",
        "else",
        "for",
        "while",
        "repeat",
        "switch",
        "case",
        "default",
        "break",
        "continue",
        "return",
        "call",
        "import",
        "include",
        "as",
        "true",
        "false",
        "null",
        "and",
        "or",
        "not",
        "any",
        "metadata",
    }
)

# Reserved for later versions. The lexer still classifies them as keywords so
# that user code cannot silently shadow a future language feature.
RESERVED: frozenset[str] = frozenset(
    {
        "extends",
        "static",
        "final",
        "const",
        "let",
        "var",
        "new",
        "this",
        "typeof",
        "instanceof",
        "delete",
        "try",
        "catch",
        "finally",
        "throw",
        "yield",
        "await",
        "async",
        "do",
        "in",
        "of",
        "enum",
        "struct",
        "typedef",
        "import",
        "export",
    }
)

# Declarations / modifiers get their own highlight bucket.
MODIFIERS: frozenset[str] = frozenset({"public", "private", "cloud", "static", "final"})
TYPES: frozenset[str] = frozenset({"void"})
LITERALS: frozenset[str] = frozenset({"true", "false", "null", "any"})

ALL_KEYWORDS: frozenset[str] = KEYWORDS | RESERVED

# Runtime namespaces that the compiler maps onto Scratch opcodes. Anything
# capitalised before a dot is also highlighted as a namespace by the grammar,
# but this list is the authoritative set.
BUILTIN_NAMESPACES: frozenset[str] = frozenset(
    {
        "Motion",
        "Looks",
        "Sound",
        "Events",
        "Control",
        "Sensing",
        "Operators",
        "Variables",
        "Lists",
        "Pen",
        "Music",
        "JSON",
        "console",
        "Timer",
        "Util",
        "Runtime",
        "Clone",
        "Stage",
    }
)

#: Extra spellings the state namespaces accept, mapped to the canonical name.
#: Shared by codegen and the completion database so a spelling can never be
#: understood by the compiler but unknown to the editor. The canonical names
#: are the ones the popup offers: ``showVariable``/``hideVariable`` for a
#: monitor and ``showList``/``hideList`` for a list.
STATE_ALIASES: dict[str, dict[str, str]] = {
    "Variables": {
        "show": "showVariable",
        "hide": "hideVariable",
    },
    "Lists": {
        "show": "showList",
        "hide": "hideList",
        "append": "add",
        "push": "add",
        "replace": "set",
        "remove": "delete",
    },
}

OPERATORS: tuple[str, ...] = (
    "**",
    "..",   # inclusive range: ``for i in 1..10``
    "==",
    "!=",
    "<=",
    ">=",
    "&&",
    "||",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "++",
    "--",
    "+",
    "-",
    "*",
    "/",
    "%",
    "!",
    "<",
    ">",
    "=",
    "?",
)

PUNCTUATION: tuple[str, ...] = ("(", ")", "{", "}", "[", "]", ",", ";", ".", ":", "#")

# ---------------------------------------------------------------------------
# Words that are not language keywords but the decompiler writes them as
# syntax: ``metadata list Stage.x at 0,0 100x24 hidden;``, ``stage: costume=0``
# and the asset comments. The grammar, the completion data and the docs all
# read these sets, so a word can never be highlighted but not completed.
# ---------------------------------------------------------------------------

#: Monitor modes: the fourth word of a ``metadata`` line, including the long
#: spellings ``largeReadout`` and ``slider(min,max)``. The parser folds case,
#: so ``SLIDER`` is the same mode.
MONITOR_MODES: frozenset[str] = frozenset(
    {"normal", "large", "largeReadout", "slider", "list", "default"}
)

#: The aliases that open a metadata line: all four describe something off the
#: canvas, and `comment`/`note` are the workspace-comment spelling.
METADATA_ANNOTATIONS: frozenset[str] = frozenset(
    {"monitor", "watch", "comment", "note"}
)

#: The structural words around a ``metadata`` line: where it goes, and what the
#: slider bounds are.
METADATA_WORDS: frozenset[str] = frozenset(
    {"pos", "at", "range", "watchers", "min", "max", "discrete", "continuous"}
)

#: The keys only the ``metadata watch`` spelling carries: the monitor's id and
#: its mode, written ``id="…" mode=default``. The decompiler emits them for a
#: monitor that shows a plain reporter (``sensing_timer`` and friends).
METADATA_KEYS: frozenset[str] = frozenset({"id", "mode", "properties"})

#: The monitor's own state. These are values, not syntax: a monitor is
#: ``shown``, ``hidden`` or ``minimized``.
METADATA_FLAGS: frozenset[str] = frozenset({"shown", "hidden", "minimized"})

#: Values a target key may take from a closed set. They are only scoped right
#: after their key — ``all`` is also a perfectly good variable name.
ROTATION_VALUES: frozenset[str] = frozenset({"all", "leftright", "none"})
VIDEO_VALUES: frozenset[str] = frozenset({"on", "off", "on-flipped"})
FLAG_VALUES: frozenset[str] = frozenset({"0", "1", "true", "false"})

#: ``stage: costume=0, volume=100, …;`` and ``Sprite: name="x", x=0, …;``
TARGET_KEYS: frozenset[str] = frozenset(
    {
        "name", "x", "y", "size", "direction", "show", "costume", "volume",
        "layer", "tempo", "video", "videoState", "videoTransparency",
        "rotation", "draggable", "namespace", "ns",
    }
)

#: The type of value each target key takes. ``jswc.codegen._check_meta`` is what
#: enforces these; the editor reads this table for hovers and completion detail,
#: so the two have to name the same types.
TARGET_KEY_TYPES: dict[str, str] = {
    "name": "text",
    "x": "number",
    "y": "number",
    "size": "number",
    "direction": "number",
    "show": "flag",
    "namespace": "text",
    "ns": "text",
    "costume": "integer",
    "volume": "number",
    "layer": "integer",
    "tempo": "number",
    "video": "video",
    "videoState": "video",
    "videoTransparency": "number",
    "rotation": "rotation",
    "draggable": "flag",
}

#: Which targets a key is valid on: the Stage has no position of its own, and
#: only the Stage has tempo and video.
TARGET_KEY_SCOPES: dict[str, str] = {
    **{key: "sprite" for key in (
        "name", "namespace", "ns", "x", "y", "size", "direction", "show",
        "rotation", "draggable",
    )},
    **{key: "both" for key in ("costume", "volume", "layer")},
    **{key: "stage" for key in ("tempo", "video", "videoState", "videoTransparency")},
}

#: The bracketed menu a ``// hook:`` annotation can carry: the two values
#: ``when [timer] > n`` may watch, and the gestures a micro:bit hat names.
#: Shared by the grammar (so ``[timer]`` is not plain prose inside a comment)
#: and by the completion inside ``// hook: when [ … ``.
HOOK_MENUS: frozenset[str] = frozenset(
    {
        "timer",
        "loudness",
        "音量",
        "moved",
        "shaken",
        "jumped",
        "front",
        "back",
        "left",
        "right",
        "up",
        "down",
        "logo up",
        "logo down",
        "screen up",
        "screen down",
        "tilt left",
        "tilt right",
        "free fall",
        "3g",
        "6g",
        "8g",
    }
)

#: ``// proccode Decalage %s %s %s`` — the placeholders say what the arguments
#: are, so they get a scope of their own instead of reading as prose.
PROCCODE_PLACEHOLDERS: frozenset[str] = frozenset(
    {"%s", "%b", "%d", "%n", "%c"}
)

#: ``// costume centerx=0 centery=0 res=1`` and
#: ``// sound rate=48000 samples=8225`` — the annotation the asset import
#: writes above an ``import`` line.
ASSET_COMMENT_WORDS: frozenset[str] = frozenset({"costume", "sound"})
ASSET_COMMENT_KEYS: frozenset[str] = frozenset(
    {"centerx", "centery", "res", "rate", "samples", "sample"}
)

# Feature switches declared with ``#enable_feature<name>;``.
FEATURES: frozenset[str] = frozenset(
    {
        "useTempVariables",
        "commentMetadata",
        "namespacedNames",
        "doObfuscation",
        # Write a project the VM runs but the editor cannot open: dangling
        # block references, a string reporter in a ``%b`` slot, and block
        # positions scattered at random. Anti-tamper, off by default.
        "corruptBlockPos",
        # Compile supported scripts to bytecode for a per-sprite interpreter.
        # Slow by design; a vanillaScratch build keeps its native blocks.
        "vmProtect",
        # The pishi.ai player's extensions (Facemesh, Arduino, AIChatBot, ...).
        # Off by default: they only exist in that player, so a build that turns
        # them on cannot be a vanilla Scratch project.
        "pishiSupport",
        # compile to blocks scratch.mit.edu can run: no TurboWarp-only loop
        # blocks, and the extensions a project cannot ship are reported
        "vanillaScratch",
        # Rename every object and stop there: variables, lists, custom block
        # labels, broadcast names and sprites become `v0`/`p0`/`c0`/`s0`, and
        # nothing else about the project changes -- the same blocks, the same
        # literals in the same slots, the same control flow. It is the rename
        # half of `doObfuscation` without the decoys, the string pools, the
        # integer constants or the state machines.
        "hideObjectNames",
    }
)

#: Obsolete feature spellings, mapped to the name that replaced them. Nothing
#: here today: the parser reports ``I0002`` for any entry it finds.
FEATURE_RENAMES: dict[str, str] = {}

# Assignment forms, used by the parser and the highlighter alike.
ASSIGN_OPS: frozenset[str] = frozenset({"=", "+=", "-=", "*=", "/=", "%="})

#: Words that read as numbers rather than names. A project is free to call a
#: variable ``Infinity`` -- the parser does not, so the decompiler has to rename
#: it, and this is where both sides agree on the list.
NUMBER_WORDS: frozenset[str] = frozenset({"Infinity", "NaN"})
