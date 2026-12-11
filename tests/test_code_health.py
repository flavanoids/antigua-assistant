#!/usr/bin/env python3
"""Cheap structural checks ruff doesn't make (the chat quality design notes, 4).

A second top-level `def` with the same name silently replaces the first: on
2026-12-06 a new `_handle_repeat` ("repeat after me") replaced the existing
"say that again" handler, and every test that used the old one failed.

Run: python3 tests/test_code_health.py   (also works under pytest)
"""

import ast
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = sorted((ROOT / "server").rglob("*.py")) + [ROOT / "antigua_satellite.py"]


def test_no_duplicate_top_level_names():
    clashes = []
    for path in SOURCES:
        if any(part.startswith("venv") or part == "__pycache__" for part in path.parts):
            continue
        tree = ast.parse(path.read_text(), str(path))
        names = Counter(n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
        clashes += [f"{path.relative_to(ROOT)}: {name}" for name, n in names.items() if n > 1]
    assert not clashes, "defined twice:\n  " + "\n  ".join(clashes)


if __name__ == "__main__":
    test_no_duplicate_top_level_names()
    print("ok")
