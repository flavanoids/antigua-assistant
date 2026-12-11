#!/usr/bin/env python3
"""Hold inline lint and type suppressions to their recorded count.

A ``# noqa``, ``# type: ignore``, ``eslint-disable`` or ``@ts-ignore``
comment switches a check off for one line, out of sight of the configs that
are reviewed. New code fixes the finding instead. The suppressions already
in the tree are recorded per file in ``suppressions-baseline.json``; this
check fails when any file has more than its count, so the number only falls.

A file with none has no entry, so once a file is free of them it stays free.
After removing some, run with ``--update`` to lower the baseline; the update
refuses to raise any count. ``--init`` records the tree as it is, once.

Usage:
    suppressions.py [--baseline suppressions-baseline.json] [--update | --init]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

# A suppression is a comment that turns a check off, by file type.
_PYTHON = re.compile(r"#\s*(noqa\b|type:\s*ignore\b)")
_SCRIPT = re.compile(r"(//|/\*|<!--)\s*(eslint-disable|@ts-ignore|@ts-expect-error|@ts-nocheck)")
_PATTERNS = {
    ".py": _PYTHON,
    ".ts": _SCRIPT,
    ".js": _SCRIPT,
    ".mjs": _SCRIPT,
    ".svelte": _SCRIPT,
}
# This file names the comments it counts; it is not one of them.
_SELF = Path(__file__).name
_GIT = shutil.which("git") or "git"


def count(root: Path) -> dict[str, int]:
    """Count the suppression comments in each file git tracks under ``root``.

    Args:
        root: The repository's top directory.

    Returns:
        Suppressions per file path (relative, forward slashes), files
        without any left out.
    """
    tracked = subprocess.run(
        [_GIT, "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout.decode()
    found: dict[str, int] = {}
    for name in filter(None, tracked.split("\0")):
        pattern = _PATTERNS.get(Path(name).suffix)
        path = root / name
        if pattern is None or path.name == _SELF or not path.is_file():
            continue
        hits = len(pattern.findall(path.read_text(encoding="utf-8", errors="replace")))
        if hits:
            found[name] = hits
    return found


def check(found: dict[str, int], allowed: dict[str, int]) -> list[str]:
    """Describe every file with more suppressions than its baseline allows.

    Args:
        found: Suppressions per file now.
        allowed: Suppressions per file in the baseline.

    Returns:
        One line per file over its count; empty when all are within.
    """
    return [
        f"{name}: {n} suppression comment(s), baseline allows {allowed.get(name, 0)}"
        for name, n in sorted(found.items())
        if n > allowed.get(name, 0)
    ]


def main() -> int:
    """Run the check, or lower the baseline with ``--update``.

    Returns:
        The process exit status.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", default="suppressions-baseline.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="lower the baseline")
    mode.add_argument("--init", action="store_true", help="record the tree as it is")
    args = parser.parse_args()

    root = Path(
        subprocess.run(
            [_GIT, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    baseline = root / args.baseline
    allowed: dict[str, int] = (
        json.loads(baseline.read_text(encoding="utf-8")) if baseline.exists() else {}
    )
    found = count(root)
    over = [] if args.init else check(found, allowed)
    if over:
        sys.stderr.write("Inline suppressions above the baseline:\n")
        sys.stderr.writelines(f"  {line}\n" for line in over)
        sys.stderr.write("Fix the finding instead; the baseline only ever goes down.\n")
        return 1
    if args.update or args.init:
        baseline.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    total, before = sum(found.values()), sum(allowed.values())
    sys.stdout.write(f"suppressions ok: {total} (baseline {before}), {len(found)} files\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
