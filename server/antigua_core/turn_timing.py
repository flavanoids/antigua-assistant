"""One "TURN" log line per turn with where its time went.

Latency is read off the log instead of benchmarked stage by stage:

  TURN route=llm total=2.61s first_audio=2.12s | stt=0.59 addressee=0.57 ...

The clock is per thread (each HTTP request runs on its own). A spoken turn
starts it before STT; a text turn starts it in dispatch_text. first_audio is
when the first reply chunk went out on MQTT, or, for a reply the bridge
publishes itself, when the response was ready.

note() adds values that aren't times (token counts, speeds), and a host's
extras() whatever it wants on every line (the fallback: load average).
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

log = logging.getLogger("antigua_core")
_local = threading.local()


def start() -> None:
    """Start this thread's turn clock, unless one is already running."""
    if getattr(_local, "t0", None) is None:
        _local.t0 = time.perf_counter()
        _local.stages = {}
        _local.first_audio = None
        _local.route = ""
        _local.notes = {}
        if on_start is not None:
            try:
                on_start(_local.t0)
            except Exception:
                log.debug("turn_timing on_start failed", exc_info=True)


extras: Callable[[], dict[str, Any]] | None = None  # every line's extras, set by the host
# (t0, t1, route, notes) on time.perf_counter's clock; energy.py
on_finish: Callable[[float, float, str, dict[str, Any]], None] | None = None
on_start: Callable[[float], None] | None = None  # (t0) when a turn's clock starts; energy.py


def add(stage: str, seconds: float) -> None:
    """Add time spent in a stage to this turn's line."""
    if getattr(_local, "t0", None) is not None:
        _local.stages[stage] = _local.stages.get(stage, 0.0) + seconds


@contextmanager
def timed(stage: str) -> Iterator[None]:
    """Time the block as ``stage``."""
    t = time.perf_counter()
    try:
        yield
    finally:
        add(stage, time.perf_counter() - t)


def note(name: str, value: object) -> None:
    """Add a value that isn't a time to this turn's line, such as the generation speed."""
    if getattr(_local, "t0", None) is not None:
        _local.notes[name] = value


def set_route(route: str) -> None:
    """Name the turn's route on its line."""
    if getattr(_local, "t0", None) is not None:
        _local.route = route


def audio_out(at: float | None = None) -> None:
    """Mark the first reply audio as out, now or at ``at``.

    ``at`` is a time.perf_counter() reading from another thread.
    """
    if getattr(_local, "t0", None) is not None and _local.first_audio is None:
        _local.first_audio = (time.perf_counter() if at is None else at) - _local.t0


def finish() -> str | None:
    """Log the turn's line and stop the clock. Returns the line (for tests)."""
    t0 = getattr(_local, "t0", None)
    if t0 is None:
        return None
    total = time.perf_counter() - t0
    first = _local.first_audio if _local.first_audio is not None else total
    stages = " ".join(f"{k}={v:.2f}" for k, v in _local.stages.items())
    notes = dict(_local.notes)
    if extras is not None:
        try:
            notes.update(extras())
        except Exception:
            log.debug("turn_timing extras failed", exc_info=True)
    if notes:
        stages = " ".join(filter(None, (stages, " ".join(f"{k}={v}" for k, v in notes.items()))))
    line = f"TURN route={_local.route or '-'} total={total:.2f}s first_audio={first:.2f}s" + (
        f" | {stages}" if stages else ""
    )
    _local.t0 = None
    log.info(line)
    if on_finish is not None:
        try:
            on_finish(t0, t0 + total, _local.route, notes)
        except Exception:
            log.debug("turn_timing on_finish failed", exc_info=True)
    return line
