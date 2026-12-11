"""The time and the date, here or in another city ("what time is it in Tokyo")."""

from __future__ import annotations

import logging

from antigua_core import time_date, turn

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer a time or date question.

    Args:
        t: The turn.

    Returns:
        The reply, or None for a world clock when no geocoder is configured
        (the model answers instead).
    """
    geocode = getattr(getattr(turn.B, "weather_provider", None), "geocode", None)
    reply = time_date.answer(t.transcript, geocode=geocode)
    if not reply:
        return None
    log.info("Time/date: %s", reply)
    return turn.speak(t, reply)
