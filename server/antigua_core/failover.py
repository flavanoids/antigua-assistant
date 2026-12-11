"""Failover decisions shared by the primary and the backup.

Kept free of servers and threads so tests/test_failover.py can drive them:

  code_digest()   a short hash of antigua_core's source. Both servers report it
                  on /health; health_alerts.py alerts when they differ (the
                  backup quietly missed the 11-09 changes for 9 days).
  LlmHealth       the primary's deep /health: Ollama answering, cached, so a
                  dead LLM hands turns to the backup instead of failing them.
  PrimaryWatch    the backup's takeover counter, with a witness check: a
                  backup that lost its own network (Sundays ~05:15, 2026-11)
                  must not take over from a healthy primary.
  handback_body() what the backup gives back on stand-down.
"""

import hashlib
import json
import socket
import time
from pathlib import Path
from threading import Lock

CORE_DIR = Path(__file__).resolve().parent


def code_digest(root: Path = CORE_DIR) -> str:
    """12 hex chars over every .py under root (path + bytes), so two hosts
    running the same antigua_core report the same value."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        h.update(p.relative_to(root).as_posix().encode())
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:12]


def tcp_reachable(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        socket.create_connection((host, int(port)), timeout=timeout).close()
        return True
    except (OSError, ValueError):
        return False


def parse_hostport(spec: str) -> tuple[str, int] | None:
    host, sep, port = str(spec).rpartition(":")
    if not sep or not host or not port.isdigit():
        return None
    return host, int(port)


def any_reachable(specs, reach=tcp_reachable) -> bool:
    """True if any "host:port" in specs accepts a TCP connection. No specs
    means no witness configured: don't block a takeover."""
    targets = [t for t in (parse_hostport(s) for s in specs or ()) if t]
    if not targets:
        return True
    return any(reach(h, p) for h, p in targets)


class LlmHealth:
    """Is the primary's LLM answering? Probed at most every `interval` s;
    unhealthy only after `fail_after` failed probes in a row, so one slow
    answer doesn't fail anything over. `probe` is a no-arg callable that
    returns True or raises/returns False."""

    def __init__(self, probe, interval: float = 5.0, fail_after: int = 2, clock=time.monotonic):
        self._probe = probe
        self._interval = interval
        self._fail_after = fail_after
        self._clock = clock
        self._lock = Lock()
        self._checked = None
        self._fails = 0

    def ok(self) -> bool:
        now = self._clock()
        # One prober at a time; the others answer from the last result.
        if (self._checked is None or now - self._checked >= self._interval) \
                and self._lock.acquire(blocking=False):
            try:
                try:
                    good = bool(self._probe())
                except Exception:
                    good = False
                self._fails = 0 if good else self._fails + 1
                self._checked = self._clock()
            finally:
                self._lock.release()
        return self._fails < self._fail_after


class PrimaryWatch:
    """The backup's view of the primary, one probe at a time.

    probe() returns "activate", "deactivate", "isolated" (the primary looks
    down but no witness answers either: it's our own network) or None.
    """

    def __init__(self, down_after: int = 2, up_after: int = 3):
        self.down_after = down_after
        self.up_after = up_after
        self.misses = 0
        self.hits = 0

    def probe(self, primary_ok: bool, active: bool, witness=lambda: True) -> str | None:
        if primary_ok:
            self.hits, self.misses = self.hits + 1, 0
            if active and self.hits >= self.up_after:
                return "deactivate"
            return None
        self.misses, self.hits = self.misses + 1, 0
        if not active and self.misses >= self.down_after:
            return "activate" if witness() else "isolated"
        return None


def _digest(data) -> str:
    return json.dumps(data, sort_keys=True)


def snapshot(timers_rev, memories, lists) -> dict:
    """What the backup held when it took over."""
    return {"timers": timers_rev, "memories": _digest(memories), "lists": _digest(lists)}


def handback_body(taken: dict, timers_rev, timers_export, memories, lists) -> dict:
    """Only what changed since `taken`; timers_export is a no-arg callable
    (the whole alarm list), called only when the timers changed."""
    body = {}
    if timers_rev != taken.get("timers"):
        body["timers"] = timers_export()
    if _digest(memories) != taken.get("memories"):
        body["memories"] = memories
    if _digest(lists) != taken.get("lists"):
        body["lists"] = lists
    return body
