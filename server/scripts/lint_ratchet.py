#!/usr/bin/env python3
"""Hold every file to its recorded lint debt, and let the debt only shrink.

The target lint standard (``ruff-target.toml``) reports far more than the
code meets today. Rather than turning rules off, ``lint-baseline.json``
records, per file and per rule, how many findings are left. This check runs
ruff with the target config and fails when any file has a finding the
baseline does not allow: a new rule broken, or more of one already counted.

A file with no findings has no baseline entry, so once a file is clean it
stays clean. After fixing findings, run with ``--update`` to lower the
baseline; the update refuses to raise any count.

A file ``ruff format`` would change counts as one ``unformatted`` finding,
so formatting ratchets the same way.

Usage:
    lint_ratchet.py [--config ruff-target.toml] [--baseline lint-baseline.json]
                    [--update | --init] [--ruff ruff]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

Debt = dict[str, dict[str, int]]


def _ruff_json(ruff: str, root: Path, args: list[str]) -> list[dict[str, str]]:
    """Run one ruff command that reports JSON and return its items.

    Args:
        ruff: Path to the ruff executable.
        root: Directory to run in.
        args: The ruff subcommand and its options.

    Returns:
        The reported items.

    Raises:
        SystemExit: If ruff fails for a reason other than reporting findings.
    """
    result = subprocess.run(
        [ruff, *args, "--output-format", "json", "."],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        sys.exit(f"ruff failed ({result.returncode}): {result.stderr.strip()}")
    return json.loads(result.stdout or "[]")


def ruff_findings(ruff: str, config: Path) -> Debt:
    """Count lint findings and unformatted files, per file and rule.

    Args:
        ruff: Path to the ruff executable.
        config: The target ruff config; file paths are reported relative to
            its directory.

    Returns:
        Mapping of relative file path to a mapping of rule code to count.
        A file ``ruff format`` would change counts once, as ``unformatted``.
    """
    root = config.parent.resolve()
    items = _ruff_json(ruff, root, ["check", "--config", str(config), "--exit-zero", "--quiet"])
    items += _ruff_json(ruff, root, ["format", "--config", str(config), "--check", "--quiet"])
    counts: dict[str, Counter[str]] = {}
    for item in items:
        rel = Path(item["filename"]).resolve().relative_to(root).as_posix()
        code = item["code"] or "syntax"
        file_counts = counts.setdefault(rel, Counter())
        if code != "unformatted" or not file_counts["unformatted"]:
            file_counts[code] += 1
    return {f: dict(sorted(c.items())) for f, c in sorted(counts.items())}


def regressions(current: Debt, baseline: Debt) -> list[str]:
    """List every file and rule whose count is above what the baseline allows.

    Args:
        current: Findings now.
        baseline: Findings allowed.

    Returns:
        One human-readable line per regression, empty when there are none.
    """
    lines = []
    for path, rules in current.items():
        allowed = baseline.get(path, {})
        for code, count in rules.items():
            if count > allowed.get(code, 0):
                lines.append(f"{path}: {code} {allowed.get(code, 0)} -> {count}")
    return lines


def main() -> int:
    """Compare ruff's findings with the baseline, or lower the baseline.

    Returns:
        0 when nothing regressed, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("ruff-target.toml"))
    parser.add_argument("--baseline", type=Path, default=Path("lint-baseline.json"))
    parser.add_argument(
        "--update", action="store_true", help="rewrite the baseline to the current, lower counts"
    )
    parser.add_argument(
        "--init", action="store_true", help="write the first baseline, whatever the counts"
    )
    parser.add_argument("--ruff", default=shutil.which("ruff") or "ruff")
    args = parser.parse_args()

    current = ruff_findings(args.ruff, args.config)
    total = sum(sum(r.values()) for r in current.values())
    if args.init:
        args.baseline.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
        sys.stdout.write(f"baseline written: {total} findings in {len(current)} files\n")
        return 0

    baseline: Debt = json.loads(args.baseline.read_text())
    bad = regressions(current, baseline)
    if bad:
        sys.stderr.write("lint ratchet: findings above the baseline:\n")
        sys.stderr.writelines(f"  {line}\n" for line in bad)
        sys.stderr.write("Fix them; the baseline only ever goes down.\n")
        return 1
    if args.update:
        args.baseline.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
    allowed = sum(sum(r.values()) for r in baseline.values())
    sys.stdout.write(
        f"lint ratchet ok: {total} findings (baseline {allowed}), {len(current)} files with debt\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
