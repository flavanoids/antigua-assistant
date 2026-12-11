"""One stopwatch for the house: start, stop, reset, "how long has it been"."""

from __future__ import annotations

import time

from antigua_core import turn
from antigua_core.intents import utility

_stopwatch: dict[str, float | None] = {"started": None, "elapsed": 0.0}
_UNITS = ((3600, "hour"), (60, "minute"), (1, "second"))


def _spoken_span(seconds: float) -> str:
    """Say a length of time: "1 hour, 2 minutes and 5 seconds".

    Args:
        seconds: The length.

    Returns:
        The span as said; "zero seconds" for none.
    """
    rest = round(seconds)
    parts = []
    for size, unit in _UNITS:
        n, rest = divmod(rest, size)
        if n:
            parts.append(f"{n} {unit}{'' if n == 1 else 's'}")
    if not parts:
        return "zero seconds"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}"


def _elapsed() -> float:
    """Seconds on the stopwatch, counting the current run."""
    started = _stopwatch["started"]
    run = time.time() - started if started else 0.0
    return float(_stopwatch["elapsed"] or 0.0) + run


def _start(t: turn.Turn, *, running: bool) -> turn.Response:
    if running:
        return turn.speak(t, f"The stopwatch is already running: {_spoken_span(_elapsed())}.")
    was_stopped = bool(_stopwatch["elapsed"])
    _stopwatch["started"] = time.time()
    return turn.speak(t, "Stopwatch running again." if was_stopped else "Stopwatch started.")


def _stop(t: turn.Turn, total: float, *, running: bool) -> turn.Response:
    if running:
        _stopwatch.update(started=None, elapsed=total)
        return turn.speak(t, f"Stopped at {_spoken_span(total)}.")
    if not total:
        return turn.speak(t, "The stopwatch isn't running.")
    return turn.speak(t, f"The stopwatch is stopped at {_spoken_span(total)}.")


def handle(t: turn.Turn) -> turn.Response:
    """Start, stop, reset or read the stopwatch.

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    action = utility.parse_stopwatch(t.transcript)
    running = _stopwatch["started"] is not None
    if action == "start":
        return _start(t, running=running)
    if action == "reset":
        _stopwatch.update(started=time.time() if running else None, elapsed=0.0)
        return turn.speak(t, "Stopwatch reset." + (" It's still running." if running else ""))
    total = _elapsed()
    if action == "stop":
        return _stop(t, total, running=running)
    if not running and not total:
        return turn.speak(t, "The stopwatch isn't running.")
    return turn.speak(t, f"{_spoken_span(total)}{'' if running else ', stopped'}.")
