#!/usr/bin/env python3
"""antigua_core/sqlite_util.py: connections commit, roll back, and close.

python3 tests/test_sqlite_util.py      # also works under pytest
"""

import importlib
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
importlib.import_module("_isolated")  # temp data dir; must precede antigua_core
sqlite_util = importlib.import_module("antigua_core.sqlite_util")

DB = Path(tempfile.mkdtemp()) / "t.db"


def _count() -> int:
    with sqlite_util.connection(DB, timeout=1) as db:
        return db.execute("SELECT COUNT(*) FROM t").fetchone()[0]


def test_commits_and_closes():
    with sqlite_util.connection(DB, timeout=1) as db:
        db.execute("CREATE TABLE IF NOT EXISTS t (x)")
        db.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(sqlite3.ProgrammingError):  # closed, as it should be
        db.execute("SELECT 1")
    assert _count() == 1


def test_rolls_back_on_error():
    before = _count()

    def insert_then_fail() -> None:
        with sqlite_util.connection(DB, timeout=1) as db:
            db.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError

    with pytest.raises(RuntimeError):
        insert_then_fail()
    assert _count() == before


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
