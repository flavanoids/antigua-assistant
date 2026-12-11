"""Small pieces of spoken English that many skills' replies share."""

from __future__ import annotations

import datetime as dt

_PAIR = 2


def join(items: list[str], *, serial_comma: bool = True) -> str:
    """Join items the way they are said: "milk, eggs, and bread".

    Args:
        items: One or more items, in order.
        serial_comma: Whether a comma comes before the final "and".

    Returns:
        The spoken list; a single item as is, two joined with "and".
    """
    if len(items) == 1:
        return items[0]
    if len(items) == _PAIR:
        return f"{items[0]} and {items[1]}"
    last = ", and" if serial_comma else " and"
    return f"{', '.join(items[:-1])}{last} {items[-1]}"


_NOON = 12


def clock(hour: int, minute: int) -> str:
    """Say a time of day: "7 AM", "7:30 PM", "noon", "midnight".

    Args:
        hour: 0-23.
        minute: 0-59.

    Returns:
        The time as said.
    """
    if minute == 0 and hour == _NOON:
        return "noon"
    if minute == 0 and hour == 0:
        return "midnight"
    at = dt.time(hour, minute)
    return at.strftime("%-I %p") if minute == 0 else at.strftime("%-I:%M %p")


_TEENS = range(11, 14)  # 11th, 12th, 13th, not 11st
_SUFFIXES = {1: "st", 2: "nd", 3: "rd"}


def ordinal(n: int) -> str:
    """Write a day or position as an ordinal: 1st, 2nd, 3rd, 11th, 22nd.

    Args:
        n: The number.

    Returns:
        The number with its suffix.
    """
    suffix = "th" if n % 100 in _TEENS else _SUFFIXES.get(n % 10, "th")
    return f"{n}{suffix}"
