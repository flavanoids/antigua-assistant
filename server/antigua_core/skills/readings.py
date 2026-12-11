"""Live readings: the house's temperature and AC, air quality and pollen, market prices.

Each answer also puts its series in focus, so "chart that" draws it.
"""

from __future__ import annotations

import logging

from antigua_core import charts, focus, turn
from antigua_core import climate as climate_skill
from antigua_core import live as live_skill
from antigua_core.intents.climate import parse_climate_request
from antigua_core.intents.live import parse_air_request, parse_market_request
from antigua_core.intents.timers import resolve_duration

log = logging.getLogger("antigua_core")

_INDOOR_SERIES = ("temp", "humidity", "running", "setpoint")


def handle_climate(t: turn.Turn) -> turn.Response | None:
    """Answer about the house's climate, or note the windows open or closed.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    kind = parse_climate_request(t.transcript)
    if kind is None:
        return None
    if kind in ("windows_open", "windows_closed"):
        reply = climate_skill.windows(kind, resolve_duration(t.transcript))
    else:
        reply = climate_skill.answer(kind)
    log.info("Climate: %s -> %r", kind, reply)
    if kind in _INDOOR_SERIES:
        focus.note_series(charts.Subject("indoor", "the house's temperature"), "climate")
    return turn.speak(t, reply)


def handle_air(t: turn.Turn) -> turn.Response:
    """Say the air quality or the pollen count.

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    kind = parse_air_request(t.transcript)
    pollen = kind == "pollen"
    reply = live_skill.pollen_answer() if pollen else live_skill.air_answer()
    if reply is None:
        reply = f"I can't get {'the pollen count' if pollen else 'the air quality'} right now."
    log.info("Air: %s -> %r", kind, reply)
    if kind in ("air", "pollen"):
        label = "the pollen" if pollen else "the air quality"
        focus.note_series(charts.Subject(kind, label), "air")
    return turn.speak(t, reply)


def handle_market(t: turn.Turn) -> turn.Response | None:
    """Say a stock, index or crypto price.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    req = parse_market_request(t.transcript)
    if req is None:
        return None
    reply = live_skill.market_answer(req.kind, req.key)
    log.info("Market: %s %s -> %r", req.kind, req.key, reply)
    if reply and not reply.startswith("I couldn't"):
        label = f"{req.key} stock" if req.kind == "stock" else req.key
        focus.note_series(charts.Subject("market", label, market=(req.kind, req.key)), "market")
    return turn.speak(t, reply or "I can't get market prices right now.")
