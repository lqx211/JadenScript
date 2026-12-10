"""Command line interface: ``python -m jswc <command>``."""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
import urllib.error
from pathlib import Path

from . import __version__, html, include, lints, ui
from .codegen import DEFAULT_OBF_FLATTEN, DEFAULT_OBF_POOLS, Codegen
from .gtm_blocks import GTM_EXTENSION
from .keysim_blocks import KEYSIM_EXTENSION
from .penplus_blocks import PENPLUS_EXTENSION
from .lexer import tokenize
from .parser import Parser
from .sb3 import build_project_dict, sb3_bytes, write_project_json, write_sb3
from .include import Source
from .tokens import JswError
from .validator import validate

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_ERROR = 2
EXIT_INTERRUPTED = 130

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _read(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8-sig")


def _load(path: str | Path, defines: set[str] | None = None) -> Source:
    """Read a source file with its ``include`` lines expanded."""
    return include.expand(path, defines=defines)


def _parse(path: str | Path, lenient: bool = True) -> tuple[Parser, object]:
    parser = Parser(tokenize(_read(path)), lenient=lenient)
    return parser, parser.parse()


def _parse_source(source: Source, lenient: bool = True) -> tuple[Parser, object]:
    parser = Parser(tokenize(source.text), lenient=lenient)
    return parser, parser.parse()


def _err(message: str) -> None:
    sys.stdout.flush()
    print(message, file=sys.stderr)


#: Diagnostics that mean the round trip is lossy: a name that had to change, and
#: a block that had no source spelling. Both compile back into a project that
#: runs the same but is not the file that came in.
LOSSY_CODES = {"I0001", "W0008"}


def _is_lossy(note: str) -> bool:
    entry = ui.classify(note)
    return entry.severity == "error" or entry.code in LOSSY_CODES


def _report_diagnostics(notes: list[str], source: str | Source | None, name: str,
                        suffix: str = "") -> tuple[int, int, int]:
    """Print the diagnostics ``--loglevel`` allows; returns ``(errors, warnings, info)``."""
    errors = warnings = info = 0
    for note in notes:
        entry = ui.classify(note)
        if not ui.shows(entry.severity, ui.THEME.loglevel):
            continue
        text = ui.format_diagnostic(*_locate(note, source, name))
        if suffix:
            text += ui.muted(f"  {suffix}")
        _err(text)
        if entry.severity == "error":
            errors += 1
        elif entry.severity == "warning":
            warnings += 1
        else:
            info += 1
    return errors, warnings, info


def _locate(note: str, source: str | Source | None,
            name: str) -> tuple[str, str | None, str]:
    """Point a diagnostic at the module it came from, not at the joined text."""
    if not isinstance(source, Source):
        return note, source, name
    line, col, body = ui.split_position(note)
    if line is None:
        return note, source.text, name
    file, real = source.origin(line)
    # `format_diagnostic` indexes the *whole* text by line number, so it needs
    # the module's text and the module's own line, not the joined pair.
    return f"{real}:{col}: {body}", _file_text(file), Path(file).name


def _file_text(path: str) -> str:
    text = _FILE_CACHE.get(path)
    if text is None:
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
        except OSError:
            text = ""
        _FILE_CACHE[path] = text
    return text


_FILE_CACHE: dict[str, str] = {}


def _tally(errors: int, warnings: int, info: int = 0) -> str:
    theme = ui.THEME
    parts = []
    if info:
        parts.append(theme.paint(f"{info} info", theme.blue))
    if warnings:
        parts.append(theme.paint(f"{warnings} warning{'s' if warnings != 1 else ''}", theme.yellow))
    if errors:
        parts.append(theme.paint(f"{errors} error{'s' if errors != 1 else ''}", theme.red))
    if not parts:
        parts.append(theme.paint("no diagnostics", theme.green))
    return "  " + ui.separator().join(parts)


def _stats(parts: list[tuple[str, str]]) -> str:
    """``blocks 1,336 · extensions 6`` with dim labels and cyan values."""
    theme = ui.THEME
    chunks = [f"{ui.muted(label + ' ')}{theme.paint(str(value), theme.cyan)}"
              for label, value in parts]
    return "  " + ui.separator().join(chunks)


def _project_stats(project) -> dict[str, int]:
    blocks = sum(len(target.blocks) for target in project.targets)
    sprites = sum(1 for target in project.targets if not target.is_stage)
    return {"blocks": blocks, "sprites": sprites}


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_check(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    try:
        loaded = _load(args.source, _defines(args))
    except include.IncludeError as exc:
        _err(ui.failure(str(exc)))
        return EXIT_FAILED
    source = loaded.text
    name = Path(args.source).name
    if args.format != "text":
        # Machine-readable: the editor reads these, so print nothing else.
        _emit_machine_diagnostics(args.source, args.format)
        return EXIT_OK
    print(ui.heading(f"checking {args.source}"))
    parser, program = _parse_source(loaded, lenient=True)

    functions = sum(len(cls.funcs) for cls in program.classes)
    print(ui.success(f"parsed {ui.accent(str(len(program.classes)))} class(es), "
                     f"{ui.accent(str(functions))} function(s)"))
    for cls in program.classes:
        print(f"  {ui.muted(ui.THEME.symbol('bullet'))} "
              f"{ui.THEME.paint(cls.name, ui.THEME.bold, ui.THEME.blue)}  "
              f"{ui.muted(f'{len(cls.funcs)} function(s)')}")

    notes = list(parser.diagnostics) + lints.run(program)
    errors, warnings, info = _report_diagnostics(notes, loaded, name)
    print(_tally(errors, warnings, info))
    print(ui.muted(f"  {name}{ui.separator()}{ui.elapsed(time.perf_counter() - started)}"))
    if args.strict and warnings:
        _err(ui.failure("strict mode: warnings are treated as errors"))
        return EXIT_FAILED
    return EXIT_OK


SEVERITY_LETTER = {"error": "E", "warning": "W", "info": "I"}


def _emit_machine_diagnostics(path: str, style: str) -> None:
    """``--format=efm`` / ``--format=json``: exactly what an editor can parse.

    ``efm`` is ``file:line:col: T: message (CODE)``, which is a plain
    ``errorformat`` (``%f:%l:%c: %t: %m``) for Vim, efm-langserver and
    nvim-lint alike.
    """
    parser = Parser(tokenize(_read(path)), lenient=True)
    notes = list(parser.diagnostics)
    try:
        program = parser.parse()
        notes.extend(lints.run(program))
    except JswError as exc:
        # A hard parse error stops the parser before it can collect anything,
        # so the exception itself is the diagnostic.
        notes.append(f"{exc.line}:{exc.col}: {exc.message}")
    rows = []
    for note in notes:
        entry = ui.classify(note)
        if not ui.shows(entry.severity, ui.THEME.loglevel):
            continue
        line, col, body = ui.split_position(note)
        code, message = ui.split_code(body)
        rows.append({
            "file": path,
            "line": line,
            "col": col,
            "code": code,
            "severity": entry.severity,
            "message": message.strip(),
        })
    if style == "json":
        print(json.dumps(rows, indent=1, ensure_ascii=False))
        return
    for row in rows:
        where = f"{row['file']}:{row['line']}:{row['col']}"
        letter = SEVERITY_LETTER.get(row["severity"], "E")
        suffix = f" ({row['code']})" if row["code"] else ""
        print(f"{where}: {letter}: {row['message']}{suffix}")


def cmd_ast(args: argparse.Namespace) -> int:
    parser, program = _parse(args.source)
    if args.json:
        print(json.dumps(_to_json(program), indent=2, ensure_ascii=False))
    else:
        _print_tree(program)
    _report_diagnostics(list(parser.diagnostics), _read(args.source), Path(args.source).name)
    return EXIT_OK


def cmd_tokens(args: argparse.Namespace) -> int:
    result = tokenize(_read(args.source))
    for tok in result.tokens:
        print(f"{tok.line:>4}:{tok.col:<4} {tok.kind.value:<8} {tok.value!r}")
    _err(ui.muted(f"  {ui.count(len(result.tokens))} tokens"
                  f"{ui.separator()}{ui.count(len(result.comments))} comments"))
    return EXIT_OK


def cmd_minify(args: argparse.Namespace) -> int:
    """Shrink a .sb3 / project.json in place of rewriting the source."""
    import zipfile

    from .minify import JSON_LIMIT, check_project, encoded_size, minify_project

    source_path = Path(args.source)
    raw = source_path.read_bytes()
    assets: dict[str, int] = {}
    if raw[:2] == b"PK":
        with zipfile.ZipFile(source_path) as archive:
            names = archive.namelist()
            if "project.json" not in names:
                _err(ui.failure("this zip has no project.json"))
                return EXIT_FAILED
            data = json.loads(archive.read("project.json"))
            assets = {
                name: archive.getinfo(name).file_size
                for name in names if name != "project.json"
            }
    else:
        data = json.loads(raw)

    report = minify_project(data, assets)
    issues = check_project(data)
    for issue in issues:
        _err(ui.format_diagnostic(issue, None, source_path.name))
    if issues:
        _err(ui.failure("the rewrite left a dangling reference; nothing written"))
        return EXIT_FAILED

    output = Path(args.output or source_path.with_name(
        source_path.stem + "-min" + source_path.suffix))
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    if source_path.suffix == ".json":
        output.write_text(payload, encoding="utf-8")
    else:
        with zipfile.ZipFile(source_path) as archive, \
                zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as out:
            out.writestr("project.json", payload)
            for name in archive.namelist():
                if name != "project.json":
                    out.writestr(name, archive.read(name))

    print(ui.success(f"Minified {ui.THEME.paint(str(output), ui.THEME.bold)}"))
    print(_stats([
        ("project.json", f"{report.before:,} -> {ui.count(report.after)}"),
        ("saved", f"{100 * report.saved / max(1, report.before):.1f}%"),
        ("ids", ui.count(report.ids)),
        ("fields", ui.count(report.fields)),
    ]))
    for line in report.size_verdict():
        print("  " + line)
    if args.require and report.over_limit():
        _err(ui.failure("over Scratch's limit: this project cannot be shared as it stands"))
        return EXIT_FAILED
    return EXIT_OK


def cmd_decompile(args: argparse.Namespace) -> int:
    from .decompile import decompile
    from .sb3_read import load_sb3

    source_path = Path(args.source)
    with ui.Spinner(f"Decompiling {ui.accent(source_path.name)}") as spinner:
        loaded = load_sb3(args.source)
        t_load = time.perf_counter()
        source, diagnostics, extra_files = decompile(
            loaded,
            asset_prefix=args.assets_prefix,
            max_inline=args.max_inline,
            include_assets=not args.skip_assets,
        )
        t_lowered = time.perf_counter()
        output = Path(args.output or source_path.with_suffix(".jsw"))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(source, encoding="utf-8")

        asset_dir = output.parent / args.assets_prefix.strip("/")
        written = 0
        if loaded.assets and not args.skip_assets:
            asset_dir.mkdir(parents=True, exist_ok=True)
            for asset_name, payload in loaded.assets.items():
                (asset_dir / asset_name).write_bytes(payload)
                written += 1
        for asset_name, payload in extra_files.items():
            target = asset_dir / asset_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
        t_done = time.perf_counter()

    took = spinner.stop()

    errors, warnings, info = _report_diagnostics(diagnostics, None, source_path.name)
    print(ui.success(f"Decompiled {ui.THEME.paint(str(output), ui.THEME.bold)}"))
    print(_stats([
        ("sprites", ui.count(len(loaded.sprites))),
        ("assets", ui.count(written)),
        ("lines", ui.count(source.count("\n") + 1)),
        ("time", ui.elapsed(took)),
    ]))
    if extra_files:
        kinds = ", ".join(sorted({Path(n).suffix for n in extra_files}))
        print(_stats([("state files", f"{ui.count(len(extra_files))} ({kinds})")]))
    if errors or warnings or info:
        print(_tally(errors, warnings, info))
    if args.verbose:
        _err("  " + ui.separator().join(ui.muted(f"{k} {v}") for k, v in (
            ("read", ui.elapsed(t_load - spinner.started)),
            ("lower", ui.elapsed(t_lowered - t_load)),
            ("write", ui.elapsed(t_done - t_lowered)),
        )))
    if args.strict_roundtrip:
        lossy = [note for note in diagnostics if _is_lossy(note)]
        if lossy:
            _err(ui.failure(
                f"strict round trip: {len(lossy)} of these would not come back "
                "the same"
            ))
            _err(ui.muted("  a rename or an unsupported block is a difference "
                          "between the project and the source"))
            for note in lossy[:10]:
                _err("  " + ui.muted(note))
            if len(lossy) > 10:
                _err(ui.muted(f"  … and {len(lossy) - 10} more"))
            return EXIT_FAILED
    return EXIT_OK


def cmd_build(args: argparse.Namespace) -> int:
    source_path = Path(args.source)
    defines = _defines(args)
    try:
        loaded = _load(args.source, defines)
    except include.IncludeError as exc:
        _err(ui.failure(str(exc)))
        return EXIT_FAILED
    source_text = loaded.text
    name = source_path.name

    with ui.Spinner(f"Compiling {ui.accent(name)}") as spinner:
        #: A diagnostic that has to stop the build even without --strict: the
        #: project would load and half-work, which is worse than not building.
        fatal = False
        parser, program = _parse_source(loaded, lenient=not args.strict)
        t_parse = time.perf_counter()
        codegen = Codegen(
            program,
            seed=source_path.stem,
            locals_mode=args.locals,
            warp=args.warp,
            strict=args.strict,
            base_dir=source_path.resolve().parent,
            allow_undefined=args.allow_undefined,
            features=set(args.enable),
            obf_junk=args.obf_junk,
            obf_flatten=args.obf_flatten,
            obf_ints=args.obf_ints,
            obf_pools=args.obf_pools,
            obf_scrub=args.obf_scrub,
            only_sprite=args.only_sprite,
            vm_budget=args.vm_budget,
            vm_style=args.vm_style,
            vm_seed=args.vm_seed,
            vm_split=args.vm_split,
            vm_crypt=args.vm_crypt,
            column_height=args.layout_height,
            layout_mode=args.layout,
        )
        project = codegen.compile()
        if "SCRATCH" in defines and GTM_EXTENSION in project.extensions:
            # Not a warning: a Scratch build can neither ship the extension nor
            # reach the camera the blocks exist for, so the project would load
            # with every `gtm_*` block undefined.
            fatal = True
            codegen.diagnostics.append(
                "0:0: E0080 gtm is a TurboWarp-only extension (it needs an "
                "unsandboxed player for the camera and WebGL); drop the gtm calls "
                "for a scratch build, or build without --target scratch"
            )
        if "SCRATCH" in defines and PENPLUS_EXTENSION in project.extensions:
            fatal = True
            codegen.diagnostics.append(
                "0:0: E0091 PenPlus is the Pen+ extension, which draws through "
                "WebGL on the pen layer; Scratch cannot load a custom extension, "
                "so drop the PenPlus calls for a scratch build, or build without "
                "--target scratch"
            )
        if "SCRATCH" in defines and KEYSIM_EXTENSION in project.extensions:
            fatal = True
            codegen.diagnostics.append(
                "0:0: E0084 keySim is a TurboWarp extension; Scratch cannot load a "
                "custom extension, so drop the keySim calls for a scratch build, "
                "or build without --target scratch"
            )
        t_codegen = time.perf_counter()
        issues = validate(project, corrupt=codegen.corrupt_block_pos)
        t_validate = time.perf_counter()

    took = spinner.stop()

    errors, warnings, info = _report_diagnostics(list(parser.diagnostics), loaded, name)
    more_errors, more_warnings, more_info = _report_diagnostics(
        list(codegen.diagnostics), loaded, name)
    errors += more_errors
    warnings += more_warnings
    info += more_info
    if codegen.plan is not None and args.allow_undefined and codegen.plan.errors:
        _err("")
        _report_diagnostics(list(codegen.plan.errors), loaded, name,
                            suffix="allowed by --allow-undefined")
    for issue in issues:
        _err(ui.format_diagnostic(issue, None, name))
        errors += 1

    failed = bool(issues) or fatal
    if codegen.diagnostics and args.strict:
        failed = True
        _err(ui.failure("strict mode: diagnostics are treated as errors"))
    elif issues:
        _err(ui.failure("the generated project is structurally invalid"))
    elif fatal:
        _err(ui.failure("this build cannot carry the blocks it uses; nothing written"))

    if failed:
        _err(_tally(errors, warnings, info))
        _err(ui.muted("  run `jswc codes` to look up a code"))
        return EXIT_FAILED

    output = Path(args.output or source_path.with_suffix(".sb3"))
    if args.project_json:
        path = write_project_json(project, output.with_suffix(".json"),
                                  minify=args.minify)
        payload = sb3_bytes(project, minify=args.minify) if args.html else b""
    else:
        path, _data = write_sb3(project, output, minify=args.minify)
        payload = Path(path).read_bytes() if args.html else b""
    html_path = None
    hosted = None
    if args.html:
        # After the project is on disk: a packaging failure must not lose the
        # build that already succeeded.
        try:
            if args.self_hosted:
                # Everything the page loads, from the folder it lives in: a host
                # with `script-src 'self'` / `connect-src 'self'` refuses the
                # `data:` extensions and the CDN alike.
                hosted = html.self_hosted(
                    payload,
                    Path(path).with_suffix(".html"),
                    extension_urls=project.extension_urls,
                    title=args.html_title,
                    turbo=args.html_turbo,
                )
                html_path = Path(path).with_suffix(".html")
            else:
                html_path = html.pack(
                    payload,
                    Path(path).with_suffix(".html"),
                    extension_urls=project.extension_urls.values(),
                    title=args.html_title,
                    turbo=args.html_turbo,
                )
        except (html.HtmlError, urllib.error.URLError, OSError) as exc:
            _err(ui.failure(str(exc)))
            _err(ui.muted(f"  {path} was written; --html produced nothing"))
            return EXIT_FAILED
    took_total = time.perf_counter() - spinner.started

    stats = _project_stats(project)
    # What Scratch will say about it. Its limit is on the *uncompressed*
    # project.json and on each asset, and a project that cannot be shared should
    # hear that at build time rather than at upload time.
    size_report = None
    if args.minify or args.minify_require:
        from .minify import JSON_LIMIT, encoded_size

        with_data = _data if not args.project_json else json.loads(Path(path).read_text())
        largest = max((len(payload) for payload in project.assets.values()), default=0)
        size_report = (encoded_size(with_data), largest)
    print(ui.success(f"Compiled {ui.THEME.paint(str(path), ui.THEME.bold)}"))
    print(_stats([
        ("blocks", ui.count(stats["blocks"])),
        ("sprites", ui.count(stats["sprites"])),
        ("classes", ui.count(len(program.classes))),
        ("time", ui.elapsed(took_total)),
    ]))
    if project.extensions:
        print(f"  {ui.muted('extensions ')}"
              f"{ui.THEME.paint(', '.join(project.extensions), ui.THEME.magenta)}")
    if size_report is not None:
        from .minify import ASSET_LIMIT, JSON_LIMIT

        json_bytes, largest = size_report
        for label, value, limit in (("project.json", json_bytes, JSON_LIMIT),
                                    ("largest asset", largest, ASSET_LIMIT)):
            state = "OK" if value <= limit else "OVER"
            ink = ui.THEME.green if state == "OK" else ui.THEME.red
            print(f"  {ui.muted(f'{label:<14}')}"
                  f"{ui.THEME.paint(f'{value:,}', ui.THEME.bold)} "
                  f"{ui.muted(f'(Scratch limit {limit:,})')} "
                  f"{ui.THEME.paint(state, ink, ui.THEME.bold)}")
        if json_bytes > JSON_LIMIT or largest > ASSET_LIMIT:
            if args.minify_require:
                _err(ui.failure("over Scratch's sharing limit; --minify-require asks "
                                "for a failure here"))
                return EXIT_FAILED
            print(ui.muted("            Scratch will refuse to share this as it stands"))
    if html_path is not None:
        size = html_path.stat().st_size
        note = "extensions next to the page" if hosted else "self-contained"
        print(f"  {ui.muted('html      ')}"
              f"{ui.THEME.paint(str(html_path), ui.THEME.bold)} "
              f"{ui.muted(f'({size / 1_000_000:.1f} MB, {note})')}")
        if hosted:
            assets = hosted["assets"]
            files = [p for p in assets.rglob("*") if p.is_file()]
            moved = sum(p.stat().st_size for p in files)
            print(f"  {ui.muted('assets    ')}"
                  f"{ui.THEME.paint(str(assets), ui.THEME.bold)} "
                  f"{ui.muted(f'({len(files)} files, {moved / 1_000_000:.1f} MB)')}")
            print(ui.muted("            upload the page and that folder together; "
                           "the page does not run without it"))
        else:
            print(ui.muted("            a host that sends a Content-Security-Policy "
                           "needs --self-hosted"))
    if errors or warnings or info:
        print(_tally(errors, warnings, info))
        if errors:
            print(ui.muted("  the project was written anyway; pass --strict to fail "
                           "on diagnostics"))
    if args.verbose:
        phases = [
            ("parse", ui.elapsed(t_parse - spinner.started)),
            ("generate", ui.elapsed(t_codegen - t_parse)),
            ("validate", ui.elapsed(t_validate - t_codegen)),
            ("write", ui.elapsed(took)),
        ]
        _err("  " + ui.separator().join(ui.muted(f"{k} {v}") for k, v in phases))
    return EXIT_OK


def cmd_codes(args: argparse.Namespace) -> int:
    """Print the diagnostic catalogue: one line per code, in numeric order."""
    theme = ui.THEME
    print(ui.heading("diagnostic codes"))
    needle = (args.search or "").lower()
    shown = [
        m for m in ui.MESSAGES
        if m is not ui.FALLBACK
        and (not args.severity or m.severity == args.severity)
        and (not needle or needle in m.code.lower() or needle in m.title.lower()
             or needle in m.hint.lower())
    ]
    if not shown:
        print(ui.muted("  no code matches"))
        return EXIT_OK
    print()
    for message in sorted(shown, key=lambda m: m.code):
        colour = theme.red if message.severity == "error" else theme.yellow
        print(f"  {theme.paint(message.code, colour, theme.bold)}  {message.title}")
        if args.explain and message.hint:
            print(ui.muted(f"        {message.hint.replace('``', '')}"))
    print()
    print(ui.muted(f"  {len(shown)} code(s)"))
    return EXIT_OK


def cmd_features(_args: argparse.Namespace) -> int:
    from .keywords import FEATURES

    print(ui.heading("language features"))
    for feature in sorted(FEATURES):
        print(f"  {ui.THEME.symbol('bullet')} "
              f"{ui.THEME.paint(feature, ui.THEME.bold, ui.THEME.blue)}")
    print(ui.muted("  enable with --enable FEATURE (repeatable)"))
    return EXIT_OK


def _to_json(node):
    if isinstance(node, (tuple, list)):
        return [_to_json(item) for item in node]
    if hasattr(node, "__dataclass_fields__"):
        out = {"kind": type(node).__name__}
        for field in dataclasses.fields(node):
            out[field.name] = _to_json(getattr(node, field.name))
        return out
    return node


def _print_tree(program) -> None:
    for cls in program.classes:
        print(f"{ui.THEME.paint('class', ui.THEME.bold, ui.THEME.magenta)} "
              f"{ui.THEME.paint(cls.name, ui.THEME.bold, ui.THEME.blue)}")
        for fn in cls.funcs:
            params = ", ".join(fn.params)
            print(f"  {ui.muted(fn.visibility)} "
                  f"{ui.THEME.paint(fn.qualified, ui.THEME.cyan)}({params})  "
                  f"{ui.muted(f'[{len(fn.body)} stmt(s)]')}")


# ---------------------------------------------------------------------------
# argument parsing
# ---------------------------------------------------------------------------

EPILOG = """\
examples:
  jswc build examples/hello.jsw -o build/hello.sb3
  jswc decompile project.sb3 -o project.jsw
  jswc check project.jsw --strict
  jswc build project.jsw --enable useTempVariables --enable commentMetadata
  jswc codes --severity warning
  jswc features

exit codes:
  0  success
  1  build failed (structural problems or --strict)
  2  the source could not be read, parsed or compiled
"""


def _defines(args: argparse.Namespace) -> set[str]:
    """The names ``#ifdef`` may ask about, from ``-D`` and ``--target``.

    ``--target`` is not a mode switch the compiler branches on -- it is
    shorthand for one define, so the two builds of a machine that has to run in
    both places differ only where the source says they do.
    """
    names = set(getattr(args, "define", None) or ())
    target = getattr(args, "target", None)
    if target is not None:
        names.add(target.upper())
    return names


def _add_define_flags(parser: argparse.ArgumentParser) -> None:
    """``-D`` / ``--target``, for every command that has to read the sources."""
    parser.add_argument("-D", "--define", action="append", default=[], metavar="NAME",
                        help="define NAME for #ifdef, e.g. -D TURBOWARP (repeatable)")
    parser.add_argument("--target", choices=("scratch", "turbowarp"), default=None,
                        help="shorthand for -D SCRATCH or -D TURBOWARP: the two builds "
                             "of a machine that has to run in both places")


def _add_visual_flags(parser: argparse.ArgumentParser) -> None:
    """``--no-color`` / ``--plain`` / ``--explain`` also after the command name."""
    parser.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS,
                        help="disable ANSI colour")
    parser.add_argument("--plain", action="store_true", default=argparse.SUPPRESS,
                        help="ASCII-only symbols")
    parser.add_argument("--explain", action="store_true", default=argparse.SUPPRESS,
                        help="show the hint line under each diagnostic")
    parser.add_argument("-l", "--loglevel", default=argparse.SUPPRESS, metavar="LEVEL",
                        choices=("error", "warn", "info"),
                        help="diagnostics to print: error, warn (default) or info")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jswc",
        description=f"{ui.THEME.paint('jswc', ui.THEME.bold, ui.THEME.cyan)} "
                    f"{ui.muted(f'v{__version__}')} — JadenScript ⇄ TurboWarp compiler",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"jswc {__version__}")
    parser.add_argument("--no-color", action="store_true",
                        help="disable ANSI colour (NO_COLOR is honoured too)")
    parser.add_argument("--plain", action="store_true",
                        help="ASCII-only symbols, for terminals without Unicode")
    parser.add_argument("-e", "--explain", action="store_true",
                        help="show the hint that explains each diagnostic")
    parser.add_argument("-l", "--loglevel", default="warn", metavar="LEVEL",
                        choices=("error", "warn", "info"),
                        help="diagnostics to print: error, warn (default) or info")
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>",
                                title="commands")

    build = sub.add_parser("build", help="compile a .jsw file into a .sb3 project",
                           description="Compile JadenScript to a Scratch 3 / TurboWarp project.")
    build.add_argument("source")
    build.add_argument("-o", "--output")
    build.add_argument("--locals", choices=("sprite", "thread"), default="sprite",
                       help="where bare variable names live (default: sprite-local)")
    build.add_argument("--warp", action="store_true",
                       help="run every custom block without screen refresh")
    build.add_argument("--project-json", action="store_true",
                       help="write project.json instead of a zipped .sb3")
    build.add_argument("--minify", action="store_true",
                       help="shrink project.json: short ids, no default fields (see "
                            "docs/MINIFY.md). The project loads and runs the same")
    build.add_argument("--minify-require", action="store_true",
                       help="with --minify: fail the build when project.json or any "
                            "asset is over Scratch's sharing limit")
    build.add_argument("--html", action="store_true",
                       help="also write a standalone HTML file (TurboWarp Packager; "
                            "needs node and `npm install`)")
    build.add_argument("--html-title", metavar="TEXT",
                       help="page title for the --html file (default: the file name)")
    build.add_argument("--no-html-turbo", dest="html_turbo", action="store_false",
                       help="with --html: start the page with turbo mode off. Turbo runs "
                            "the VM flat out, so a game whose animation is timed by the "
                            "frame plays faster than it does in the editor")
    build.add_argument("--self-hosted", action="store_true",
                       help="with --html: write the extensions, TensorFlow.js and the "
                            "project's model next to the page and point every URL at "
                            "them, for a host whose Content-Security-Policy allows "
                            "nothing but its own origin")
    build.add_argument("--layout", choices=("auto", "always", "never"), default="auto",
                       help="block placement: auto (default) lays out scripts that have no "
                            "recorded position, always ignores recorded positions and cleans "
                            "up every script, never leaves them where they are")
    build.add_argument("--layout-height", type=int, default=4000, metavar="PX",
                       help="how tall a column of scripts may get before a new one "
                            "starts (default: 4000, about two screens)")
    build.add_argument("--enable", action="append", default=[], metavar="FEATURE",
                       help="enable a language feature (useTempVariables, commentMetadata, "
                            "namespacedNames, doObfuscation, corruptBlockPos, vanillaScratch, "
                            "pishiSupport)")
    build.add_argument("--obf-junk", type=int, default=None, metavar="N",
                       help="with doObfuscation: junk strings to shuffle into each string "
                            "list (default: as many as it holds; 0 adds no decoys at all)")
    build.add_argument("--obf-ints", choices=("auto", "list", "none"), default="auto",
                       help="with doObfuscation: how integer literals are hidden (default "
                            "auto: one variable each, ~1.4x; list puts them in the string "
                            "lists like text, ~3.3x in a literal-heavy script; none keeps "
                            "them inline and costs nothing)")
    build.add_argument("--obf-flatten", type=int, default=DEFAULT_OBF_FLATTEN, metavar="N",
                       help="with doObfuscation: turn every hat body of at most N blocks "
                            f"into a state machine (default {DEFAULT_OBF_FLATTEN}; 0 disables)")
    build.add_argument("--obf-pools", type=int, default=DEFAULT_OBF_POOLS, metavar="N",
                       help="with doObfuscation: spread the text literals over N lists "
                            f"(default {DEFAULT_OBF_POOLS}; 1 puts them all in one list)")
    build.add_argument("--obf-scrub", action="store_true",
                       help="with doObfuscation: drop workspace comments and randomise "
                            "block positions, the last editor residue in a release build")
    _add_define_flags(build)
    build.add_argument("--vm-budget", type=int, default=1, metavar="N",
                       help="with vmProtect: instructions per interpreter loop "
                            "iteration (default 1: one per frame; 0 is treated "
                            "as 1)")
    build.add_argument("--vm-style", choices=("list", "h0"), default="h0",
                       help="with vmProtect: 'h0' (default) emits one explicit "
                            "switch case per instruction; 'list' uses __vm_step "
                            "dispatch")
    build.add_argument("--vm-seed", type=int, default=None, metavar="N",
                       help="with vmProtect: seed the randomized VM layout for "
                            "reproducible builds (default: fresh seed per build)")
    build.add_argument("--vm-split", dest="vm_split", action="store_true",
                       default=True,
                       help="with vmProtect h0 style: put each instruction body "
                            "in its own helper method (default)")
    build.add_argument("--no-vm-split", dest="vm_split", action="store_false",
                       help="with vmProtect h0 style: keep instruction bodies "
                            "inside __vm_switch")
    build.add_argument("--vm-crypt", type=int, choices=(0, 1, 2, 3), default=1,
                       metavar="N",
                       help="with vmProtect: 0 fixed layout, 1 randomized layout "
                            "(default), 2 add checksum, 3 add decoy cases")
    build.add_argument("--only-sprite", metavar="NAME", default=None,
                       help="emit the Stage and the named sprite only, for a quick "
                            "single-sprite edit loop")
    build.add_argument("--allow-undefined", action="store_true",
                       help="downgrade undefined-variable errors (needed for legacy sources)")
    build.add_argument("--strict", action="store_true",
                       help="fail when any diagnostic is reported")
    build.add_argument("-v", "--verbose", action="store_true",
                       help="show per-phase timings")
    _add_visual_flags(build)
    build.set_defaults(func=cmd_build)

    decompile = sub.add_parser("decompile", help="turn an .sb3 back into .jsw",
                               description="Recover readable JadenScript from a Scratch project.")
    decompile.add_argument("source")
    decompile.add_argument("-o", "--output")
    decompile.add_argument("--skip-assets", action="store_true",
                           help="do not extract costumes/sounds (keeps .jsa/.jsv state files)")
    decompile.add_argument("--max-inline", type=int, default=50,
                           help="lists/variables longer than this are written to .jsa/.jsv files")
    decompile.add_argument("--assets-prefix", default="assets/",
                           help="folder (next to the output) that receives costumes and sounds")
    decompile.add_argument("--strict-roundtrip", action="store_true",
                           help="exit 1 when the source cannot be rebuilt into the "
                                "same project (a rename, or a block kept as text)")
    decompile.add_argument("-v", "--verbose", action="store_true")
    _add_visual_flags(decompile)
    decompile.set_defaults(func=cmd_decompile)

    check = sub.add_parser("check", help="parse a file and print diagnostics",
                           description="Parse a file without generating a project.")
    check.add_argument("source")
    check.add_argument("--strict", action="store_true",
                       help="exit 1 when any diagnostic is reported")
    check.add_argument("--format", choices=("text", "efm", "json"), default="text",
                       help="output style; 'efm' is one 'file:line:col: T: msg' line each")
    _add_define_flags(check)
    _add_visual_flags(check)
    check.set_defaults(func=cmd_check)

    ast_cmd = sub.add_parser("ast", help="dump the parsed AST")
    ast_cmd.add_argument("source")
    ast_cmd.add_argument("--json", action="store_true")
    _add_visual_flags(ast_cmd)
    ast_cmd.set_defaults(func=cmd_ast)

    tokens = sub.add_parser("tokens", help="dump the token stream")
    tokens.add_argument("source")
    _add_visual_flags(tokens)
    tokens.set_defaults(func=cmd_tokens)

    codes = sub.add_parser("codes", help="list diagnostic codes (Exxxx / Wxxxx)")
    codes.add_argument("--severity", choices=("error", "warning", "info"))
    codes.add_argument("-s", "--search", help="match a code, a title or a hint")
    _add_visual_flags(codes)
    codes.set_defaults(func=cmd_codes)

    minify = sub.add_parser("minify", help="shrink an existing .sb3 / project.json",
                            description="Rewrite a project's ids and default fields so "
                                        "the JSON is small, without changing what it does.")
    minify.add_argument("source")
    minify.add_argument("-o", "--output")
    minify.add_argument("--require", action="store_true",
                        help="fail when the result is over Scratch's sharing limit")
    minify.set_defaults(func=cmd_minify)

    features = sub.add_parser("features", help="list language feature flags")
    features.set_defaults(func=cmd_features)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        parser.print_help()
        return EXIT_OK
    args = parser.parse_args(argv)
    ui.configure(color=False if args.no_color else None,
                 unicode=False if args.plain else None,
                 explain=bool(getattr(args, "explain", False)),
                 loglevel=getattr(args, "loglevel", "warn"))
    try:
        return args.func(args)
    except JswError as exc:
        text = f"{exc.line}:{exc.col}: {exc.message}" if exc.line else exc.message
        source: str | Source | None = None
        if exc.line:
            try:
                source = _load(args.source, _defines(args))
            except include.IncludeError:
                source = ui.read_source(args.source)
        _err(ui.format_diagnostic(*_locate(text, source, Path(args.source).name)))
        return EXIT_ERROR
    except FileNotFoundError as exc:
        _err(ui.failure(f"{ui.THEME.paint('file not found', ui.THEME.red, ui.THEME.bold)}  "
                        f"{exc.filename or exc}"))
        return EXIT_ERROR
    except KeyboardInterrupt:
        _err(ui.failure("interrupted"))
        return EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
