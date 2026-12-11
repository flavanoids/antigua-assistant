"""Arithmetic, unit and currency conversions, tips and percentages (calc.py does the math)."""

from __future__ import annotations

import logging

from antigua_core import calc as calc_skill
from antigua_core import turn

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response | None:
    """Work it out ("what's 15% of 80", "how many cups in a quart").

    Args:
        t: The turn.

    Returns:
        The reply, or None when calc declines (the model answers).
    """
    reply = calc_skill.answer(t.transcript, rates=getattr(turn.B, "rates_provider", None))
    if not reply:
        return None
    log.info("Calc: %s", reply)
    return turn.speak(t, reply)
