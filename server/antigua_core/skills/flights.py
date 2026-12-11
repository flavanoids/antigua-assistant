"""Flights someone is on: track one, list them, how's it going, stop, checked bags.

The tracker (flight_watch.Tracker) follows each flight and calls out its
milestones; this skill is the voice side of it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import date

from antigua_core import flight_watch, settings, spoken, turn
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents.flights import FlightRequest, bags_answer, parse_flight_request

log = logging.getLogger("antigua_core")

# conv -> {key, expires}: "are they checking bags?" is waiting for its answer.
_pending_bags = ExpiringMap("pending_flight_bags")
_BAGS_QUESTION_S = 60
_LEAVE_SOON_S = 12 * 3600  # a leave-by time is worth saying within half a day
_NOT_TRACKING = "I'm not tracking any flights right now."


def _pick(tracker: flight_watch.Tracker, req: FlightRequest) -> list[flight_watch.Tracked]:
    """The tracked flights a status or stop request means; [] = none tracked."""
    return tracker.find(who=req.who, ident=req.ident if req.number else "")


def _track(
    t: turn.Turn, tracker: flight_watch.Tracker, req: FlightRequest, now: float
) -> turn.Response:
    """Start tracking a flight; ask about bags when the pickup depends on it."""
    tracked, reply = tracker.add(req.ident, req.spoken, req.day, req.who)
    log.info("Flights: track %s %s who=%r -> %s", req.ident, req.day, req.who, reply)
    if tracked is not None and tracker.wants_bags(tracked):
        _pending_bags[t.conversation_id] = {"key": tracked.key, "expires": now + _BAGS_QUESTION_S}
        return turn.ask(t, f"{reply} Are they checking bags?", action="flights_track")
    if tracked is not None and tracked.leg is not None:
        reply += " I'll call out each step."
    return turn.speak(t, reply, action="flights_track" if tracked else None)


def _one_line(tracker: flight_watch.Tracker, flight: flight_watch.Tracked, now: float) -> str:
    """One tracked flight, as listed: its day, or where and when it lands."""
    leg = flight.legobj()
    if leg is None:
        return (
            f"{flight.spoken} {tracker.day_words(date.fromisoformat(flight.day), now)}"
            if flight.day
            else flight.spoken
        )
    on = tracker.landing_eta(flight, now)
    who = f" for {flight.who}" if flight.who else ""
    lands = f"{tracker.airport(leg.dest, leg.dest_city)} {tracker.clock(on, now) if on else ''}"
    return f"{flight.spoken}{who}, landing at {lands}".strip()


def _list(
    t: turn.Turn, tracker: flight_watch.Tracker, _req: FlightRequest, now: float
) -> turn.Response:
    """Say every flight being tracked."""
    active = tracker.active()
    if not active:
        return turn.speak(t, "I'm not tracking any flights right now.")
    return turn.speak(
        t, f"I'm tracking {spoken.join([_one_line(tracker, f, now) for f in active])}."
    )


def _stop(
    t: turn.Turn,
    tracker: flight_watch.Tracker,
    req: FlightRequest,
    hits: list[flight_watch.Tracked],
    _now: float,
) -> turn.Response:
    """Stop tracking; ask which when several match and none was named."""
    if len(hits) > 1 and not (req.who or req.number):
        return turn.speak(
            t,
            f"I'm tracking {len(hits)} flights. Which one should I stop? "
            "Say stop tracking and the flight number.",
        )
    tracker.remove(hits)
    stopped = spoken.join([h.name() for h in hits])
    return turn.speak(t, f"Okay, I've stopped tracking {stopped}.", action="flights_stop")


def _bags(
    t: turn.Turn,
    tracker: flight_watch.Tracker,
    req: FlightRequest,
    hits: list[flight_watch.Tracked],
    _now: float,
) -> turn.Response:
    """Note whether the latest-matching flight has checked bags."""
    checked = req.aspect == "yes"
    tracker.set_bags(hits[-1], checked)
    if checked:
        return turn.speak(t, "Okay, I'll plan the pickup for checked bags.")
    return turn.speak(t, "Okay, carry-ons only. I'll plan the pickup for that.")


def _status(
    t: turn.Turn,
    tracker: flight_watch.Tracker,
    req: FlightRequest,
    hits: list[flight_watch.Tracked],
    now: float,
) -> turn.Response:
    """How a flight is doing: the soonest to land when several match and none was named."""
    soonest = min(hits, key=lambda f: tracker.landing_eta(f, now) or float("inf"))
    return turn.speak(t, tracker.status(soonest, req.aspect, now))


_Unmatched = Callable[[turn.Turn, flight_watch.Tracker, FlightRequest, float], turn.Response]
_Matched = Callable[
    [turn.Turn, flight_watch.Tracker, FlightRequest, list[flight_watch.Tracked], float],
    turn.Response,
]
_BEFORE_LOOKUP: dict[str, _Unmatched] = {"track": _track, "list": _list}
_AFTER_LOOKUP: dict[str, _Matched] = {"stop": _stop, "bags": _bags, "status": _status}


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer a flight request.

    Args:
        t: The turn.

    Returns:
        The reply, or None (the model answers) when flights are off, the
        request isn't one, or a status question names nothing tracked.
    """
    req = parse_flight_request(t.transcript) if settings.FLIGHTS_ENABLED else None
    if req is None:
        return None
    tracker = flight_watch.get()
    now = time.time()
    if req.kind in _BEFORE_LOOKUP:
        return _BEFORE_LOOKUP[req.kind](t, tracker, req, now)
    hits = _pick(tracker, req)
    if not hits:
        return None if req.kind == "status" else turn.speak(t, _NOT_TRACKING)
    return _AFTER_LOOKUP.get(req.kind, _status)(t, tracker, req, hits, now)


def handle_pending_bags(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the answer to "are they checking bags?", if it is one.

    Args:
        t: The turn.

    Returns:
        The reply, or None when nothing is waiting or this isn't a yes or no.
    """
    pending = _pending_bags.pop(t.conversation_id, None)
    if not (isinstance(pending, dict) and time.time() < pending["expires"] and t.transcript):
        return None
    checked = bags_answer(t.transcript)
    if checked is None:
        return None
    tracker = flight_watch.get()
    hit = [f for f in tracker.active() if f.key == pending["key"]]
    if not hit:
        return None
    tracker.set_bags(hit[0], checked)
    leave = tracker.leave_time(hit[0], time.time())
    when = ""
    if leave is not None and leave - time.time() < _LEAVE_SOON_S:
        when = f" Right now that means leaving about {tracker.clock(leave)}."
    lead = "Okay, checked bags." if checked else "Okay, carry-ons only."
    return turn.speak(t, f"{lead} I'll tell you when to leave.{when}", action="flights_bags")
