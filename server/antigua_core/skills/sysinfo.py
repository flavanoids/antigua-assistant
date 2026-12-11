"""How the server and the network are doing ("how's the server", "is the internet down")."""

from __future__ import annotations

import logging

from antigua_core import sysinfo, turn
from antigua_core.intents.sysinfo import parse_sysinfo_request
from antigua_core.music_intents import parse_music

log = logging.getLogger("antigua_core")

_COULD_NOT_READ = "I couldn't read the system stats just now."
# With the internet down (netstatus), these can only time out: say so at once.
_NEEDS_INTERNET = {
    "news": "get the news",
    "podcast": "play podcasts",
    "sports": "check scores",
    "market": "check prices",
    "air": "check the air quality",
    "hours": "look up store hours",
    "commute": "check traffic",
}


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer a system or network status question.

    A failure reading the stats is logged and answered with an apology; it
    never fails the turn.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    kind = parse_sysinfo_request(t.transcript)
    if kind is None:
        return None
    try:
        reply = (
            sysinfo.net_answer(kind[4:]) if kind.startswith("net_") else sysinfo.system_answer(kind)
        )
    except Exception:
        log.exception("Sysinfo: %s", kind)
        reply = _COULD_NOT_READ
    log.info("Sysinfo: %s -> %r", kind, reply)
    return turn.speak(t, reply)


def offline_reply(t: turn.Turn, route: str) -> turn.Response | None:
    """Say at once that an online-only request can't run while the internet is down.

    Args:
        t: The turn.
        route: Where the turn was routed.

    Returns:
        The reply, or None when the route works offline.
    """
    what = _NEEDS_INTERNET.get(route)
    if route == "music":
        intent = parse_music(t.transcript)
        if intent is not None and intent.kind == "play":
            what = "play from Apple Music"  # pause, skip and volume stay local
    if what is None:
        return None
    reply = f"I can't {what} right now. {sysinfo.offline_phrase()}"
    log.info("Offline: %s -> %r", route, reply)
    return turn.speak(t, reply)
