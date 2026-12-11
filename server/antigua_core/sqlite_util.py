"""One correct way to open a short-lived SQLite connection.

``with sqlite3.connect(path) as db:`` commits or rolls back at the end of the
block but never closes the connection; it stays open until the garbage
collector finds it. :func:`connection` does both, so callers keep writing
``with ...() as db:`` and get a closed connection afterwards.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@contextmanager
def connection(path: str | Path, timeout: float) -> Iterator[sqlite3.Connection]:
    """Open a connection that commits on success, rolls back on error, and closes.

    Args:
        path: The database file.
        timeout: Seconds to wait for a lock held by another connection.

    Yields:
        The open connection.
    """
    conn = sqlite3.connect(path, timeout=timeout)
    try:
        with conn:
            yield conn
    finally:
        conn.close()
