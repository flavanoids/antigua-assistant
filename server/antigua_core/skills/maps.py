"""Maps and charts on the kiosk, and follow-ups about the place in focus.

"Show it on the map" puts lettered pins up (then "how long to B" works
while it's up); "graph that" charts the forecast, a stock, the air or the
house's temperature; "what time do they close?" asks about the place just
talked about.
"""

from __future__ import annotations

import copy
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from antigua_core import charts, focus, turn
from antigua_core import hours as hours_skill
from antigua_core import pineda as pineda_skill
from antigua_core import weather as weather_skill
from antigua_core.commute import Place
from antigua_core.commute import describe as commute_describe
from antigua_core.intents.followup import (
    MapRequest,
    parse_chart_request,
    parse_map_request,
    parse_place_followup,
)
from antigua_core.skills import places as places_skill

log = logging.getLogger("antigua_core")

_MAP_SECONDS = 60
_CHART_SECONDS = 60
_MAX_PINS = 8
_PLACES_SAID = 3  # pins described out loud; the rest are "and more"
_NO_DISPLAY = "I couldn't reach the display."


@dataclass
class _Lettered:
    """The places the map lettered, while it's up.

    "How long to B" still means B after "when does A close" made A the focus.
    """

    places: list[Place] = field(default_factory=list)
    until: float = 0.0

    def up(self) -> list[Place]:
        """The lettered places, while the map is still up."""
        return self.places if time.time() < self.until else []


_lettered = _Lettered()


def _letter(i: int) -> str:
    return chr(ord("A") + i)


def _private(p: Place) -> bool:
    return bool(p.private or p.kind in ("home", "favorite"))


def _pin_detail(p: Place) -> str:
    return " · ".join(x for x in (p.street, p.district or p.locality or p.city) if x)


def _map_point(p: Place, *, private: bool) -> tuple[float, float]:
    """Where the pin goes; favorites and home go on the screen ~100 m off."""
    d = 3 if private else 5
    return round(p.lat, d), round(p.lon, d)


def _resolve(t: turn.Turn, name: str) -> list[Place] | turn.Response:
    """The places ``name`` means near home, or the reply when there are none."""
    try:
        status, val = turn.B.commute.resolver.resolve(name, nearest=True)
    except Exception:  # a failed lookup is said, never guessed
        log.exception("Map: resolving %r", name)
        return turn.speak(t, "I couldn't look that up right now.")
    if status == "home":
        return [turn.B.commute.places.home()]
    if status == "none":
        return turn.speak(t, f"I couldn't find {name} near you.")
    if status == "nearest":
        return [p for p in val if p is not None]
    if status == "ask":
        return list(val[1])
    return [val]


def _places_for(t: turn.Turn, req: MapRequest) -> list[Place] | turn.Response:
    """The places to pin: the one named, else the place in focus and its alternatives."""
    if req.place is not None:
        return _resolve(t, req.place)
    f = focus.get("place")
    if f is None:
        return turn.speak(t, "Which place should I put on the map?")
    return [f.data, *f.alts]


def _route(
    req: MapRequest, places: list[Place]
) -> tuple[list[list[float]], tuple[float, float] | None]:
    """The drive from home, when asked for or when one place is shown: (line, start)."""
    main = places[0]
    if not (req.route or len(places) == 1):
        return [], None
    commute = turn.B.commute
    trip = None
    last = getattr(commute, "last_trip", None)
    if last and last[0].lat == main.lat and last[0].lon == main.lon:
        trip = last[1]
    elif req.route:
        try:
            trip = commute.router.route(commute.places.home(), main)
        except Exception:  # the pins still go up without the line
            log.exception("Map: route to %s", main.name)
    points = getattr(trip, "points", None) or []
    if not points:
        return [], None
    line = [[round(a, 4), round(b, 4)] for a, b in points]
    return line, _map_point(commute.places.home(), private=True)


def _pins(places: list[Place]) -> list[dict[str, Any]]:
    drive_minutes = getattr(turn.B.commute, "drive_minutes", lambda _p: None)
    pins = []
    for i, p in enumerate(places):
        private = _private(p)
        lat, lon = _map_point(p, private=private)
        minutes = drive_minutes(p)
        pins.append(
            {
                "id": _letter(i),
                "lat": lat,
                "lon": lon,
                "label": p.name,
                "detail": "" if private else _pin_detail(p),
                "eta": f"{minutes} min" if minutes else "",
            }
        )
    return pins


def _wording(places: list[Place], *, routed: bool) -> tuple[str, str]:
    """(the map's title, the reply)."""
    main = places[0]
    if len(places) == 1:
        title = f"Route to {main.name}" if routed else main.name  # the pin carries the street
        route = "the route to " if routed else ""
        return title, f"Here's {route}{places_skill.focus_label(main)} on the map."
    one_name = len({p.name for p in places}) == 1
    title = f"{main.name} near you" if one_name else "Places near you"
    where = []
    for i, p in enumerate(places[:_PLACES_SAID]):
        street = commute_describe(p) if one_name else ""
        where.append(
            f"{_letter(i)} is {'the one ' + street if street else places_skill.focus_label(p)}"
        )
    reply = "Here they are on the map. " + "; ".join(where)
    return title, reply + (", and more." if len(places) > _PLACES_SAID else ".")


def handle_map(t: turn.Turn) -> turn.Response | None:
    """Put places on the map: "show it on the map", "the closest Lowe's", "show me the route".

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    req = parse_map_request(t.transcript)
    if req is None or turn.B.commute is None:
        return None
    display = turn.B.pineda
    if display is None:
        return turn.speak(t, "I can't show a map from here.")
    found = _places_for(t, req)
    if isinstance(found, dict):
        return found
    places = found[:_MAX_PINS]
    route, start = _route(req, places)
    title, reply = _wording(places, routed=bool(route))
    try:
        display.show_map(title, _pins(places), route=route, start=start, seconds=_MAP_SECONDS)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: map failed: %s", e)
        return turn.speak(t, _NO_DISPLAY)
    _lettered.places, _lettered.until = places, time.time() + _MAP_SECONDS
    focus.set("place", places_skill.focus_label(places[0]), places[0], "map", alts=places[1:])
    log.info("Map: %d pin(s)%s for %r", len(places), " + route" if route else "", t.transcript)
    return turn.speak(t, reply, action="pineda_map")


def _now_for_charts() -> datetime:
    """Home's wall-clock time, naive, as forecasts are keyed."""
    provider = getattr(turn.B, "weather_provider", None)
    if provider is not None:
        return weather_skill.now_local(provider.home.tz)
    return datetime.now(tz=UTC).astimezone().replace(tzinfo=None)


def _subject(t: turn.Turn, what: str | None, now: datetime) -> charts.Subject | turn.Response:
    """What to chart: what was named, else the series in focus; a reply when neither."""
    if what is None:
        f = focus.get("series")
        if f is None:
            return turn.speak(
                t,
                "I can graph the weather, a stock, the air quality, the pollen "
                "or the house's temperature. Which one?",
            )
        subject: charts.Subject = f.data
        return subject
    named = charts.subject_for(what, now)
    if named is None:
        return turn.speak(t, f"I don't have numbers to graph for {what}.")
    return named


def handle_chart(t: turn.Turn) -> turn.Response | None:
    """Chart it on the display ("graph that", "chart Tesla stock"); the reply is its takeaway.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    req = parse_chart_request(t.transcript)
    if req is None:
        return None
    now = _now_for_charts()
    subject = _subject(t, req.what, now)
    if isinstance(subject, dict):
        return subject
    display = turn.B.pineda
    if display is None:
        return turn.speak(t, "I can't show a chart from here.")
    chart = charts.build(subject, getattr(turn.B, "weather_provider", None), now)
    if chart is None:
        log.info("Chart: nothing for %s (%r)", subject.what, t.transcript)
        return turn.speak(t, f"I couldn't get the numbers for {subject.label} right now.")
    try:
        display.show_chart(chart.card(), seconds=_CHART_SECONDS)
    except pineda_skill.PinedaError as e:
        log.warning("Pineda: chart failed: %s", e)
        return turn.speak(t, _NO_DISPLAY)
    focus.note_series(subject, "chart")
    log.info(
        "Chart: %s, %d points x %d series for %r",
        subject.what,
        len(chart.x),
        len(chart.series),
        t.transcript,
    )
    return turn.speak(t, chart.takeaway, action="pineda_chart")


def _which_place(
    t: turn.Turn, f: focus.Focus, letter: str | None, *, alt: bool
) -> tuple[Place, list[Place]] | turn.Response | None:
    """(the place meant, the others): a map letter, "the other one", or the one in focus."""
    if letter:
        pins = _lettered.up()
        i = ord(letter) - ord("A")
        if i >= len(pins):
            return turn.speak(t, f"There's no {letter} on the map.")
        return pins[i], pins[:i] + pins[i + 1 :]
    if alt:
        return (f.alts[0], [f.data]) if f.alts else None
    return f.data, list(f.alts)


def _eta(t: turn.Turn, place: Place, f: focus.Focus, others: list[Place]) -> turn.Response:
    label = place.label
    try:
        reply = turn.B.commute.trip_reply(place, "eta")
    except Exception:  # a failed lookup is said, never guessed
        log.exception("Focus: trip to %s", label)
        return turn.speak(t, "I couldn't get directions right now.")
    focus.set("place", label, place, f.source, alts=others)  # trip_reply drops the alts
    return turn.speak(t, reply.text)


def handle_place_followup(t: turn.Turn) -> turn.Response | None:
    """Answer about the place just talked about ("what time do they close?", "how far is B?").

    The place is passed on as found, not looked up again by name: "Lowe's"
    again could be a different store.

    Args:
        t: The turn.

    Returns:
        The reply, or None for the web search (told which place "they" is).
    """
    f = focus.get("place")
    if f is None or turn.B.commute is None:
        return None
    req = parse_place_followup(t.transcript, letters=len(_lettered.up()) > 1)
    if req is None:
        return None
    picked = _which_place(t, f, req.letter, alt=req.alt)
    if picked is None or isinstance(picked, dict):
        return picked
    found, others = picked
    label = places_skill.focus_label(found)
    place = copy.copy(found)
    place.label = label
    focus.set("place", label, place, f.source, alts=others)  # "they" now means this one
    log.info(
        "Focus: %r -> %s %s (%s %.0fs ago)",
        t.transcript,
        req.kind,
        place.osm or ("favorite" if place.private else label),
        f.source,
        f.age(),
    )
    if req.kind == "eta":
        return _eta(t, place, f, others)
    if req.kind in ("phone", "address", "website"):
        return turn.speak(t, hours_skill.details(req.kind, place))
    reply = places_skill.hours_reply(req.kind, place, req.day)
    return turn.speak(t, reply) if reply is not None else None
