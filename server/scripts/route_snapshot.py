#!/usr/bin/env python3
"""Check that real requests still route the way they did, without running them.

tests/fixtures/routing.yaml holds hand-written phrases and runs in CI. This
script covers what people actually said: it reads every transcript in the
server logs (``STT [..s]: <text>`` lines), routes each one through
``classify()`` only, and compares the result with a snapshot. Nothing is
executed: no timers are set and nothing is played or spoken.

The transcripts are household speech, so the snapshot stays in the
git-ignored data directory and this check runs on the server, never in CI.

Usage:
    route_snapshot.py --record   # write data/route_snapshot.tsv from today's code
    route_snapshot.py            # compare; exit 1 if any request routes differently
"""

from __future__ import annotations

import argparse
import gzip
import importlib
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

REPO = Path(__file__).resolve().parents[2]
# The live checkout is the repository's main worktree; this script may run
# from a development worktree, whose data/ and logs/ are empty.
_GIT_COMMON = REPO / ".git"
LIVE = Path(
    os.environ.get("ANTIGUA_LIVE_DIR")
    or (
        REPO
        if _GIT_COMMON.is_dir()
        else Path(_GIT_COMMON.read_text().split("gitdir:")[1].strip()).parents[2]
    )
)
SNAPSHOT = LIVE / "data" / "route_snapshot.tsv"
STT_LINE = re.compile(r"STT \[[0-9.]+s\]: (.+)$")


def transcripts(log_dir: Path) -> list[str]:
    """Collect every distinct transcript from the server logs, rotated ones included.

    Args:
        log_dir: The directory holding server.log and its rotations.

    Returns:
        The distinct transcripts, sorted.
    """
    found: set[str] = set()
    for path in log_dir.glob("server.log*"):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = STT_LINE.search(line.rstrip("\n"))
                if match and match.group(1).strip():
                    found.add(match.group(1).strip())
    return sorted(found)


def classifier() -> Callable[[str], str]:
    """Load the server's classify() against the example config, offline.

    The modules are imported here, after the paths and config are set, the
    same way the test suites load them: tests/_isolated.py first points the
    data directory at a temporary one.

    Returns:
        The classify function.
    """
    sys.path[:0] = [str(REPO / "tests"), str(REPO / "server")]
    os.environ["ANTIGUA_CONFIG"] = str(REPO / "server" / "config" / "server.example.yaml")
    importlib.import_module("_isolated")
    srv = importlib.import_module("antigua_server")
    settings = importlib.import_module("antigua_core.settings")
    settings.configure(srv.cfg)
    settings.SEARCH_ENABLED = True
    return srv.classify


def main() -> int:
    """Record or check the route of every logged request.

    Returns:
        0 when every request routes as recorded, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--record", action="store_true", help="write the snapshot")
    parser.add_argument("--logs", type=Path, default=LIVE / "logs")
    args = parser.parse_args()

    classify = classifier()
    phrases = transcripts(args.logs)
    routes = {p: classify(p) for p in phrases}
    if args.record:
        SNAPSHOT.write_text("".join(f"{r}\t{p}\n" for p, r in routes.items()), encoding="utf-8")
        SNAPSHOT.chmod(0o600)  # household speech: owner-only
        sys.stdout.write(f"recorded {len(routes)} requests in {SNAPSHOT}\n")
        return 0

    recorded = dict(
        reversed(line.split("\t", 1))
        for line in SNAPSHOT.read_text(encoding="utf-8").splitlines()
        if "\t" in line
    )
    changed = [
        f"  {p!r}: {recorded[p]} -> {routes[p]}"
        for p in phrases
        if p in recorded and recorded[p] != routes[p]
    ]
    new = sum(1 for p in phrases if p not in recorded)
    if changed:
        sys.stderr.write(f"{len(changed)} request(s) now route differently:\n")
        sys.stderr.write("\n".join(changed) + "\n")
        return 1
    sys.stdout.write(
        f"all {len(recorded)} recorded requests route as before "
        f"({new} new since the snapshot, not checked)\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
