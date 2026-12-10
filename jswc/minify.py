"""Shrink a ``project.json`` without changing what it does.

``jswc`` already writes the smallest JSON it can *lexically*
(``json.dumps(..., separators=(",", ":"))``), so there is nothing left to win
by reformatting. What is left is structural, and the measurements say it is
worth having: a code-heavy card like ``i386`` is 97 % ``project.json``, and its
5.7 MB sibling ``np5`` is over Scratch's own limit before it has looked at a
single asset.

Two things are removed, both things the VM already treats as absent:

* **Fields that mean "false" when they are missing.** ``shadow: false``,
  ``topLevel: false``, a position on a block that is not a script, empty
  ``inputs``/``fields``. The deserializer reads them with ``if (block.topLevel)``
  and iterates ``for…in``, so ``undefined`` and ``{}`` are the same thing.
  ``next`` is the exception: ``scratch-vm``'s own serializer writes it even when
  it is null, with a comment saying that leaving it out breaks block execution.
* **Long ids.** ``jswc``'s ``IdGen`` hands out twenty base62 characters per
  block, and each id is written about three times (its own key, its parent's
  ``next``, the input that points at it). They are replaced by the shortest ids
  in the project, allocated in *reference order* so the hottest id is one
  character -- the same trick TurboWarp's packager uses
  (``src/packager/minify/sb3.js``), and for the same reason.

Two details of the format decide the shape of this module, and both were found
by loading a wrongly-minified project rather than by reading the schema:

* the three containers are **keyed by id**, not by name --
  ``variables {id: [name, value]}``, ``lists {id: [name, [items]]}`` and
  ``broadcasts {id: name}``. The key *is* the id a block's field quotes, so it
  is the key that is rewritten.
* a sprite's block can quote a **Stage** variable's id, so the map has to be
  one map for the whole project. Remapping per target leaves those dangling.

See ``docs/MINIFY.md`` for the measurements and the plan this implements.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Scratch refuses to share a project whose ``project.json`` is over this
#: (https://en.scratch-wiki.info/wiki/Project_Size), and the limit is on the
#: *uncompressed* JSON -- which is what this module measures.
JSON_LIMIT = 5_000_000

#: ... and on any single asset.
ASSET_LIMIT = 10_000_000

#: Ids are allocated from this alphabet. A key that starts with a digit would
#: sort ahead of every other key in ``Object.keys``, and the VM starts hat
#: blocks in key order -- TurboWarp's packager carries the same warning. The
#: first character is therefore a letter and the rest may be digits.
_FIRST = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_REST = _FIRST + "0123456789"

#: Ids the VM answers to itself (``vm.runtime.monitorBlocks._blocks`` is keyed
#: by monitor id). Handing one of these out would rename a monitor's block.
RESERVED = frozenset({"of"})

#: A block's field names whose second element is an id rather than a value.
_ID_FIELDS = frozenset({"VARIABLE", "LIST", "BROADCAST_OPTION"})

#: ``blocks`` entries that are a bare ``[primitive, name, id]`` list rather than
#: an object: a compiled primitive for a variable, list or broadcast.
_PRIMITIVE_ID_SHAPES = (11, 12, 13)


def _rename_primitive_ids(desc: object, new) -> None:
    """Rewrite the ids `_primitive_ids` finds, in place."""
    if not isinstance(desc, list):
        return
    if desc and isinstance(desc[0], int) and desc[0] in _PRIMITIVE_ID_SHAPES:
        if len(desc) > 2 and isinstance(desc[2], str):
            desc[2] = new(desc[2])
        for item in desc[3:]:
            _rename_primitive_ids(item, new)
        return
    for item in desc:
        _rename_primitive_ids(item, new)


def _primitive_ids(desc: object) -> list[str]:
    """Every id a ``[11|12|13, name, id]`` primitive inside `desc` quotes.

    ``broadcast("x")`` is written as ``BROADCAST_INPUT: [1, [11, "m0", "<id>"]]``
    -- the id sits in a *list* inside the input descriptor, not in the ``blocks``
    table, so a rename that only looks at the descriptor's own slots walks past
    it. That one matters: ``lookupBroadcastByInputValue`` looks the message up
    *by id* first, so a stale id is a broadcast that is never sent.
    """
    found: list[str] = []
    stack: list[object] = [desc]
    while stack:
        item = stack.pop()
        if not isinstance(item, list):
            continue
        if item and isinstance(item[0], int) and item[0] in _PRIMITIVE_ID_SHAPES:
            if len(item) > 2 and isinstance(item[2], str):
                found.append(item[2])
            stack.extend(item[3:])
        else:
            stack.extend(item)
    return found


@dataclass
class Report:
    """What the pass did, and whether the result is uploadable."""

    before: int = 0
    after: int = 0
    ids: int = 0
    fields: int = 0
    largest_asset: int = 0
    issues: list[str] = field(default_factory=list)

    @property
    def saved(self) -> int:
        return max(0, self.before - self.after)

    def size_verdict(self) -> list[str]:
        """The two numbers Scratch measures, in the shape a build prints."""
        out = [
            f"project.json {self.after:,} bytes  (Scratch limit {JSON_LIMIT:,})  "
            f"{'OK' if self.after <= JSON_LIMIT else 'OVER'}",
        ]
        if self.largest_asset:
            out.append(
                f"largest asset {self.largest_asset:,} bytes  "
                f"(limit {ASSET_LIMIT:,})  "
                f"{'OK' if self.largest_asset <= ASSET_LIMIT else 'OVER'}"
            )
        return out

    def over_limit(self) -> bool:
        return self.after > JSON_LIMIT or self.largest_asset > ASSET_LIMIT


def encoded_size(data: dict) -> int:
    """How many bytes this project.json will be, the way ``sb3.py`` writes it."""
    import json

    return len(json.dumps(data, separators=(",", ":"), ensure_ascii=False))


# ---------------------------------------------------------------------------
# ids
# ---------------------------------------------------------------------------


def _short_ids(count: int) -> list[str]:
    """``count`` ids, shortest first, from a safe alphabet."""
    out: list[str] = []
    for first in _FIRST:
        out.append(first)
        if len(out) >= count:
            return out
    rest = 1
    while len(out) < count:
        # All ids of length `rest + 1`, in order: the first character is a
        # letter and the rest are letters or digits.
        total = len(_FIRST) * len(_REST) ** rest
        for i in range(total):
            chars = []
            value = i
            for _ in range(rest):
                value, rem = divmod(value, len(_REST))
                chars.append(_REST[rem])
            out.append(_FIRST[i // len(_REST) ** rest] + "".join(reversed(chars)))
            if len(out) >= count:
                return out
        rest += 1
    return out


def _reference_counts(data: dict) -> dict[str, int]:
    """How often each id is written, so the hottest get the shortest names."""
    counts: dict[str, int] = {}

    def bump(ident: object) -> None:
        if isinstance(ident, str):
            counts[ident] = counts.get(ident, 0) + 1

    for target in data.get("targets", []):
        for ident, block in (target.get("blocks") or {}).items():
            bump(ident)
            if isinstance(block, list):
                if block and block[0] in _PRIMITIVE_ID_SHAPES and len(block) > 2:
                    bump(block[2])
                continue
            if not isinstance(block, dict):
                continue
            bump(block.get("parent"))
            bump(block.get("next"))
            for desc in (block.get("inputs") or {}).values():
                if isinstance(desc, list):
                    for item in desc[1:]:
                        bump(item)
                    for ident in _primitive_ids(desc):
                        bump(ident)
            for desc in (block.get("fields") or {}).values():
                if isinstance(desc, list) and len(desc) > 1:
                    bump(desc[1])
        for kind in ("variables", "lists", "broadcasts"):
            for ident in target.get(kind) or {}:
                bump(ident)
    for monitor in data.get("monitors") or []:
        bump((monitor.get("params") or {}).get("id"))
    return counts


def _allocate(counts: dict[str, int]) -> dict[str, str]:
    """Sort by use count (ties by first appearance) and hand out short ids."""
    order = sorted(counts.items(), key=lambda kv: (-kv[1],))
    # `sorted` is stable, so ids seen in the same count keep their file order:
    # two builds of the same project produce the same map.
    names = _short_ids(len(order))
    mapping: dict[str, str] = {}
    spare = iter(names)
    for ident, _count in order:
        new = next(spare, None)
        while new in RESERVED:
            new = next(spare, None)
        if new is None:
            break
        mapping[ident] = new
    return mapping


# ---------------------------------------------------------------------------
# the pass
# ---------------------------------------------------------------------------


def minify_project(data: dict, assets: dict[str, int] | None = None) -> Report:
    """Rewrite ``data`` in place; return what was done and whether it fits.

    ``assets`` is ``{name: size}`` for the zip's other entries, used only for
    the size verdict -- assets are not touched here.
    """
    report = Report(before=encoded_size(data))
    if assets:
        report.largest_asset = max(assets.values()) if assets else 0

    mapping = _allocate(_reference_counts(data))

    def new(ident: object) -> object:
        return mapping.get(ident, ident) if isinstance(ident, str) else ident

    for target in data.get("targets", []):
        blocks = target.get("blocks") or {}
        rewritten: dict = {}
        for ident, block in blocks.items():
            if isinstance(block, dict):
                # Fields the VM already reads as false/empty.
                if block.get("shadow") is False:
                    del block["shadow"]
                    report.fields += 1
                if block.get("topLevel") is False:
                    del block["topLevel"]
                    block.pop("x", None)
                    block.pop("y", None)
                    report.fields += 1
                for key in ("inputs", "fields"):
                    if block.get(key) == {}:
                        del block[key]
                        report.fields += 1
                if block.get("comment") is None:
                    block.pop("comment", None)
                if block.get("parent") is not None:
                    block["parent"] = new(block["parent"])
                # `next` is written even when null on purpose: see the module
                # docstring.
                if block.get("next") is not None:
                    block["next"] = new(block["next"])
                for desc in (block.get("inputs") or {}).values():
                    if not isinstance(desc, list):
                        continue
                    for i in range(1, len(desc)):
                        if isinstance(desc[i], str):
                            desc[i] = new(desc[i])
                    _rename_primitive_ids(desc, new)
                for name, desc in (block.get("fields") or {}).items():
                    if name in _ID_FIELDS and isinstance(desc, list) and len(desc) > 1:
                        desc[1] = new(desc[1])
            elif isinstance(block, list) and block and block[0] in _PRIMITIVE_ID_SHAPES:
                if len(block) > 2:
                    block[2] = new(block[2])
            rewritten[new(ident)] = block
        target["blocks"] = rewritten
        # Every container is keyed by its id: variables are {id: [name, value]},
        # lists {id: [name, [items]]} and broadcasts {id: name}.
        for kind in ("variables", "lists", "broadcasts"):
            container = target.get(kind)
            if container:
                target[kind] = {new(key): value for key, value in container.items()}
        for comment in (target.get("comments") or {}).values():
            if isinstance(comment, dict) and comment.get("blockId"):
                comment["blockId"] = new(comment["blockId"])

    for monitor in data.get("monitors") or []:
        params = monitor.get("params") or {}
        if "id" in params:
            params["id"] = new(params["id"])
        # The value a monitor was saved with is not the variable's value: the
        # VM reads the variable at run time, so it is dead weight.
        if isinstance(monitor.get("value"), list):
            monitor["value"] = []
        elif "value" in monitor:
            monitor["value"] = 0

    meta = data.get("meta")
    if isinstance(meta, dict):
        for key in ("agent", "vm"):
            meta.pop(key, None)

    report.ids = len(mapping)
    report.after = encoded_size(data)
    return report


# ---------------------------------------------------------------------------
# the check
# ---------------------------------------------------------------------------


def check_project(data: dict) -> list[str]:
    """Structural problems a rewrite could introduce, as ``path: message``.

    Only what the minifier can break: a reference it renamed on one side and not
    the other. The full schema is ``scratch-vm``'s job (and ``test_minify`` runs
    the project in the real VM for that); this is the cheap gate that makes a
    bad rewrite a failed build instead of a broken project.
    """
    issues: list[str] = []
    stage = next((t for t in data.get("targets", []) if t.get("isStage")), None)
    global_ids = set()
    if stage:
        for kind in ("variables", "lists", "broadcasts"):
            global_ids |= set(stage.get(kind) or {})
    monitors = {(m.get("params") or {}).get("id") for m in data.get("monitors") or []}
    monitor_ids = {i for i in monitors if isinstance(i, str)}

    for index, target in enumerate(data.get("targets", [])):
        name = target.get("name") or f"targets[{index}]"
        blocks = target.get("blocks") or {}
        known = set(blocks)
        local = set()
        for kind in ("variables", "lists", "broadcasts"):
            local |= set(target.get(kind) or {})
        reachable = known | local | global_ids

        def check(ident: object, where: str) -> None:
            if ident is None or not isinstance(ident, str):
                return
            if ident not in reachable and ident not in monitor_ids:
                issues.append(f"{name}: {where} -> {ident!r} does not exist")

        for ident, block in blocks.items():
            if isinstance(block, dict):
                check(block.get("parent"), f"{ident}.parent")
                check(block.get("next"), f"{ident}.next")
                for slot, desc in (block.get("inputs") or {}).items():
                    if not isinstance(desc, list):
                        continue
                    for i in range(1, len(desc)):
                        if isinstance(desc[i], str):
                            check(desc[i], f"{ident}.inputs[{slot}][{i}]")
                    for quoted in _primitive_ids(desc):
                        check(quoted, f"{ident}.inputs[{slot}] primitive")
                for slot, desc in (block.get("fields") or {}).items():
                    if slot in _ID_FIELDS and isinstance(desc, list) and len(desc) > 1:
                        check(desc[1], f"{ident}.fields[{slot}]")
            elif isinstance(block, list) and block and block[0] in _PRIMITIVE_ID_SHAPES:
                if len(block) > 2:
                    check(block[2], f"{ident}[2]")
    return issues
