#!/usr/bin/env python3
"""Where the bytes of a .sb3 actually are, against Scratch's two limits.

A Scratch project may be shared only if `project.json` is under 5 MB and no
single asset is over 10 MB. One number ("we are at 5.8 MB") tells you nothing
about what to do next, because a project is two very different things wearing
one coat: code, which grows a block at a time, and *state* -- the lists a song
was baked into -- which grows a note at a time. This prints both, so a feature
can be judged by where it lands and a data change by what it costs.

    python3 tools/size_report.py build/np5-upload.sb3
    python3 tools/size_report.py build/np5.sb3 --top 12 --json

The limit is on the *uncompressed* `project.json`, not on the file on disk: a
36 MB zip can be perfectly legal and a 2 MB one can be refused.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from collections import Counter
from pathlib import Path

JSON_LIMIT = 5 * 1000 * 1000      # Scratch's own wording: "must not exceed 5 MB"
ASSET_LIMIT = 10 * 1000 * 1000


def measure(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        raw = archive.read("project.json")
        infos = [i for i in archive.infolist() if i.filename != "project.json"]
    data = json.loads(raw)

    lists = []
    for target in data["targets"]:
        if not target.get("isStage"):
            continue
        for _, (name, value) in target.get("lists", {}).items():
            if isinstance(value, list) and value:
                lists.append({
                    "name": name,
                    "items": len(value),
                    "bytes": len(json.dumps(value, separators=(",", ":"))),
                })

    code = []
    opcodes = Counter()
    for target in data["targets"]:
        size = 0
        count = 0
        for block in target["blocks"].values():
            if isinstance(block, dict) and "opcode" in block:
                count += 1
                opcodes[block["opcode"]] += 1
        if count:
            # The target without its state: what its *scripts* cost.
            size = len(json.dumps(target["blocks"], separators=(",", ":"))) if count else 0
        code.append({"name": target["name"], "blocks": count, "bytes": size})
    code.sort(key=lambda row: row["bytes"], reverse=True)
    lists.sort(key=lambda row: row["bytes"], reverse=True)

    assets = [{"name": i.filename, "bytes": i.file_size} for i in infos]
    assets.sort(key=lambda row: row["bytes"], reverse=True)
    return {
        "project": path.name,
        "json": len(raw),
        "json_limit": JSON_LIMIT,
        "zip_on_disk": path.stat().st_size,
        "lists": lists,
        "code": code,
        "opcodes": opcodes.most_common(),
        "assets": assets,
        "asset_bytes": sum(row["bytes"] for row in assets),
    }


def report(result: dict, top: int) -> str:
    out = []
    json_bytes = result["json"]
    limit = result["json_limit"]
    out.append(f"{result['project']}")
    out.append(f"  project.json  {json_bytes:>10,}  "
               f"{'✔' if json_bytes <= limit else '✖'} limit {limit:,} "
               f"({json_bytes * 100 / limit:.1f}% used, "
               f"{(limit - json_bytes) / 1000:+,.0f} KB headroom)")
    out.append(f"  zip on disk   {result['zip_on_disk']:>10,}")
    out.append(f"  assets        {result['asset_bytes']:>10,} in {len(result['assets'])} files")

    lists = result["lists"]
    list_bytes = sum(row["bytes"] for row in lists)
    code_bytes = sum(row["bytes"] for row in result["code"])
    blocks = sum(row["blocks"] for row in result["code"])
    out.append("")
    out.append(f"  state (lists) {list_bytes:>10,}  {list_bytes * 100 / json_bytes:4.1f}% of the JSON")
    out.append(f"  code (blocks) {code_bytes:>10,}  {code_bytes * 100 / json_bytes:4.1f}% "
               f"({blocks:,} blocks, {code_bytes / max(blocks, 1):.0f} B each)")
    out.append("")

    out.append("  largest lists")
    for row in lists[:top]:
        out.append(f"    {row['name']:22} {row['items']:>7} items {row['bytes']:>9,} "
                   f"{row['bytes'] / max(row['items'], 1):5.1f} B/item")
    out.append("")
    out.append("  code by sprite")
    for row in result["code"][:top]:
        if row["blocks"]:
            out.append(f"    {row['name']:22} {row['blocks']:>6} blocks {row['bytes']:>9,}")
    out.append("")
    out.append("  top opcodes")
    for opcode, count in result["opcodes"][:top]:
        out.append(f"    {opcode:32} {count:>6}")
    if result["assets"]:
        out.append("")
        out.append("  largest assets")
        for row in result["assets"][:top]:
            flag = "" if row["bytes"] <= ASSET_LIMIT else "  ✖ over 10 MB"
            out.append(f"    {row['name']:34} {row['bytes']:>11,}{flag}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", nargs="+", help="one or more .sb3 files")
    parser.add_argument("--top", type=int, default=8, help="rows per table (default 8)")
    parser.add_argument("--json", action="store_true", help="the whole report as JSON")
    args = parser.parse_args(argv)

    results = [measure(Path(p)) for p in args.project]
    if args.json:
        print(json.dumps(results, indent=1))
    else:
        print("\n\n".join(report(r, args.top) for r in results))
    over = [r for r in results if r["json"] > r["json_limit"]
            or any(a["bytes"] > ASSET_LIMIT for a in r["assets"])]
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())
