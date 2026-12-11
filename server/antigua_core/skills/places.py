"""Places: how they are named in replies, and store hours."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from antigua_core import focus, turn
from antigua_core import hours as hours_skill
from antigua_core.commute import describe as commute_describe
from antigua_core.intents.live import parse_hours_request

if TYPE_CHECKING:
    from datetime import date

    from antigua_core.commute import Place

log = logging.getLogger("antigua_core")


def focus_label(p: Place) -> str:
    """Name a place the way a reply says it: its label, or "the H-E-B on Main Street".

    Args:
        p: The place.

    Returns:
        The name as said.
    """
    if p.label:
        return p.label
    where = commute_describe(p)
    return f"the {p.name} {where}" if where else p.name


def hours_reply(kind: str, place: Place, day: date | None = None) -> str | None:
    """Answer an hours question from the place's OpenStreetMap opening hours.

    Args:
        kind: What was asked ("open_now", "close_time"...).
        place: The place.
        day: The day asked about, or None for today.

    Returns:
        The reply, or None when the place has no readable hours.
    """
    week = (
        hours_skill.parse_opening_hours(hours_skill.opening_hours(place) or "")
        if place.osm
        else None
    )
    if week is None:
        log.info("Hours: no readable hours for %s (%s)", place.label or place.name, place.osm)
        return None
    reply = hours_skill.answer(kind, place.label or place.name, week, day)
    log.info("Hours: %s %s -> %r", kind, place.osm, reply)
    return reply


def _store(name: str) -> Place | None:
    """The store ``name`` means: the nearest of a chain, or the first of a shared name."""
    try:
        status, val = turn.B.commute.resolver.resolve(name)
    except Exception:  # a store we can't look up is the web search's turn
        log.exception("Hours: resolving %r", name)
        return None
    if status == "ask":
        val, status = val[1][0], "found"
    if status != "found" or not val.osm:
        log.info("Hours: no store for %r (%s)", name, status)
        return None
    place: Place = val
    return place


def handle_hours(t: turn.Turn) -> turn.Response | None:
    """Say when a store opens or closes ("is H-E-B open", "when does Costco close Sunday").

    Args:
        t: The turn.

    Returns:
        The reply, or None for the web search to try.
    """
    req = parse_hours_request(t.transcript)
    if turn.B.commute is None or req is None:
        return None
    place = _store(req.place)
    reply = hours_reply(req.kind, place, req.day) if place else None
    if place is None or reply is None:
        return None
    focus.set("place", place.label or place.name, place, "hours")  # "what's their number?" next
    return turn.speak(t, reply)
