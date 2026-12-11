"""Scores and schedules for the household's teams, and Formula 1."""

from __future__ import annotations

import logging

from antigua_core import sports, turn

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer a sports question from the configured provider.

    Args:
        t: The turn.

    Returns:
        The reply, or None (the model answers) when there is no provider or
        the provider has no answer.
    """
    provider = getattr(turn.B, "sports_provider", None)
    if provider is None:
        return None
    reply = sports.answer(t.transcript, provider)
    if not reply:
        return None
    log.info("Sports: %s", reply)
    return turn.speak(t, reply)
