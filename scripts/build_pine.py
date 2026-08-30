"""Assemble the distributed Pine scripts from their shared fragments.

The indicator and the strategy must compute byte-identically the same signals.
The only way to guarantee that is for there to be exactly one copy of the
signal logic, so `pine/src/core.pine` is a fragment and this script sandwiches
it between a head (the `indicator()` / `strategy()` declaration and imports)
and a tail (rendering and alerts, or order placement).

Pine has no include mechanism and no compiler available offline, so this also
runs the structural checks that catch the mistakes a fragment layout invites:
a function accidentally indented into a conditional block, a stray second
declaration, an import that drifted out of the header. None of it replaces
pasting the result into the TradingView editor -- it just means the obvious
failures are caught here rather than there.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "pine" / "src"
DIST = ROOT / "pine" / "dist"

# (output name, head fragment, tail fragment)
TARGETS = (
    ("orderflow_scalper.pine", "indicator_head.pine", "indicator_tail.pine"),
    ("orderflow_scalper_strategy.pine", "strategy_head.pine", "strategy_tail.pine"),
)

CORE = "core.pine"

# TradingView publishes its `ta` library under an incrementing version number,
# and an import pinned to a version that does not exist yet fails to compile.
# 12 is the release whose requestUpAndDownVolume compares trade price against
# bid and ask on 1-tick data, which is what the delta cross-check wants. If the
# editor rejects the import line, rebuild with --ta-version set to whatever the
# library's script page currently shows.
DEFAULT_TA_VERSION = 12

# The native footprint row API (footprint.rows() and the volume_row accessors)
# is the best data this script can reach, but it is a recent Pine addition and
# a single wrong method name fails the whole compile rather than degrading. The
# block is fenced so `--no-native-rows` strips it and falls back to the
# reconstruction path, which needs no footprint API at all. That turns "the
# script will not compile" into a one-command recovery instead of a rewrite.
NATIVE_ROWS_BEGIN = "// >>> NATIVE_ROWS_BEGIN"
NATIVE_ROWS_END = "// <<< NATIVE_ROWS_END"


def strip_native_rows(text: str) -> str:
    """Remove the native footprint row block, leaving the reconstruction path."""
    out = []
    skipping = False
    for line in text.split("\n"):
        if line.strip().startswith(NATIVE_ROWS_BEGIN):
            skipping = True
            out.append("// Native footprint rows omitted from this build "
                       "(built with --no-native-rows).")
            continue
        if line.strip().startswith(NATIVE_ROWS_END):
            skipping = False
            continue
        if not skipping:
            out.append(line)
    return "\n".join(out)

# A Pine function definition, single- or multi-line body: `name(args) =>`.
FUNC_DEF = re.compile(r"^(\s*)[A-Za-z_]\w*\s*\([^)]*\)\s*=>")
DECLARATION = re.compile(r"^\s*(indicator|strategy|library)\s*\(")


def lint(name: str, text: str) -> list[str]:
    """Structural problems that would fail in the TradingView editor."""
    problems: list[str] = []
    lines = text.split("\n")

    versions = [i for i, ln in enumerate(lines, 1) if ln.startswith("//@version=")]
    if len(versions) != 1:
        problems.append(f"expected exactly one //@version line, found {len(versions)}")

    decls = [i for i, ln in enumerate(lines, 1) if DECLARATION.match(ln)]
    if len(decls) != 1:
        problems.append(f"expected exactly one script declaration, found {len(decls)}")

    for i, ln in enumerate(lines, 1):
        # Pine functions live at global scope only. An indented `f() =>` is the
        # single easiest mistake to make when moving code between fragments.
        m = FUNC_DEF.match(ln)
        if m and m.group(1):
            problems.append(f"line {i}: function defined inside a block: {ln.strip()!r}")
        if ln.startswith("import ") and i > 60:
            problems.append(f"line {i}: import must stay in the head fragment")
        if "\t" in ln:
            problems.append(f"line {i}: tab character (Pine wants spaces)")
        if ln.rstrip() != ln:
            problems.append(f"line {i}: trailing whitespace")

    return problems


def build(ta_version: int = DEFAULT_TA_VERSION, native_rows: bool = True) -> int:
    core = (SRC / CORE).read_text()
    DIST.mkdir(parents=True, exist_ok=True)

    failed = False
    for out_name, head_name, tail_name in TARGETS:
        head = (SRC / head_name).read_text()
        tail = (SRC / tail_name).read_text()
        text = head.rstrip("\n") + "\n" + core.rstrip("\n") + "\n" + tail.rstrip("\n") + "\n"
        text = text.replace("{{TA_VERSION}}", str(ta_version))
        if not native_rows:
            text = strip_native_rows(text)

        problems = lint(out_name, text)
        for p in problems:
            print(f"  {out_name}: {p}", file=sys.stderr)
        failed = failed or bool(problems)

        (DIST / out_name).write_text(text)
        print(f"  wrote pine/dist/{out_name}  ({len(text.splitlines())} lines)")

    if failed:
        print("\nlint failed", file=sys.stderr)
        return 1
    print("\nlint clean")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ta-version",
        type=int,
        default=DEFAULT_TA_VERSION,
        help="Version of the TradingView/ta library to import (default: %(default)s).",
    )
    parser.add_argument(
        "--no-native-rows",
        action="store_true",
        help="Strip the native footprint row block and use only the tick-rule "
             "reconstruction. Use this if the editor rejects footprint.rows() or "
             "any volume_row accessor.",
    )
    args = parser.parse_args()
    return build(args.ta_version, native_rows=not args.no_native_rows)


if __name__ == "__main__":
    raise SystemExit(main())
