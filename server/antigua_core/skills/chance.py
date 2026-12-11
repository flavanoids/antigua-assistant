"""Flip a coin, roll dice, pick a number."""

from __future__ import annotations

import secrets

from antigua_core import spoken, turn
from antigua_core.intents import utility

_SAID_WITH_AN = (8, 11, 18)  # "an eight", "an eleven", "an eighteen"


def _between(low: int, high: int) -> int:
    """Return a whole number from low to high, inclusive."""
    return low + secrets.randbelow(high - low + 1)


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer "flip a coin", "roll two dice", "pick a number between 1 and 10".

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    req = utility.parse_random(t.transcript)
    if req is None:
        return None
    if req[0] == "coin":
        return turn.speak(t, f"It's {secrets.choice(['heads', 'tails'])}.")
    if req[0] == "dice":
        _, count, sides = req
        rolls = [_between(1, sides) for _ in range(count)]
        if count == 1:
            article = "an" if rolls[0] in _SAID_WITH_AN else "a"
            return turn.speak(t, f"You rolled {article} {rolls[0]}.")
        each = spoken.join([str(r) for r in rolls])
        return turn.speak(t, f"You rolled {each}, for {sum(rolls)}.")
    _, low, high = req
    return turn.speak(t, f"{_between(low, high)}.")
