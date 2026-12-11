"""The front door lock and the cameras: lock it, is it locked, battery, activity, show me.

Unlocking is never done by voice. ``turn.B.security`` (security.Security)
talks to Home Assistant; it is None where no security: block or HA token is set.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from antigua_core import pineda, security, spoken, turn
from antigua_core.intents.security import parse_security_request

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("antigua_core")

_CAMERA_NAMES = {"front_door": "the front door", "garage": "the garage"}
_SECURITY_DOWN = "I can't reach the cameras and the lock right now."
_A_WEEK = 7


def _when(ts: float) -> str:
    """Say when an event happened, relative to today.

    Args:
        ts: The event's Unix time.

    Returns:
        "today at 4:12 PM", "yesterday at noon", "on Monday at 6:30 PM",
        "on September 30th at 9 AM".
    """
    at = datetime.fromtimestamp(ts, tz=UTC).astimezone()
    clock = spoken.clock(at.hour, at.minute)
    clock = clock if clock in ("noon", "midnight") else f"at {clock}"
    days = (datetime.now(tz=UTC).astimezone().date() - at.date()).days
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"yesterday {clock}"
    if days < _A_WEEK:
        return f"on {at.strftime('%A')} {clock}"
    return f"on {at.strftime('%B')} {spoken.ordinal(at.day)} {clock}"


def _by(source: str) -> str:
    """Say who made a lock change, when a voice request did."""
    if source.startswith("voice:"):
        return f", when {source.split(':', 1)[1]} asked me"
    if source == "voice":
        return ", when I was asked to"
    return ""


def activity_reply(cams: security.Security, camera: str) -> str:
    """Say when a camera last saw someone, and when the doorbell last rang.

    Args:
        cams: The security backend.
        camera: "front_door" or "garage".

    Returns:
        The reply.
    """
    where = _CAMERA_NAMES[camera]
    ring = cams.events.last(camera, ("ring",)) if camera == "front_door" else None
    seen = cams.events.last(camera, ("person",)) or cams.events.last(camera, ("motion",))
    if ring is None and seen is None:
        return f"I haven't logged any activity at {where} yet."
    parts = []
    if ring:
        parts.append(f"The doorbell last rang {_when(ring['ts'])}.")
    if seen:
        what = "a person" if seen["event"] == "person" else "motion"
        cam = "The doorbell" if camera == "front_door" else "The garage camera"
        detail = f": {seen['detail']}." if seen["detail"] else "."
        parts.append(f"{cam} last saw {what} {_when(seen['ts'])}{detail}")
    return " ".join(parts)


def _lock(t: turn.Turn, cams: security.Security, _arg: str | None) -> turn.Response:
    """Lock the front door (never unlock)."""
    result = cams.lock(f"voice:{t.speaker}" if t.speaker else "voice")
    if result == "already":
        return turn.speak(t, "The front door is already locked.")
    if result == "locking":
        return turn.speak(t, "Locking the front door now.", action="security_lock")
    if cams.lock_state() == "unlocked":
        return turn.speak(
            t,
            "The front door is unlocked, but I'm not allowed to "
            "lock it yet. Give my Eufy account control of the lock.",
        )
    return turn.speak(t, "I can't reach the front door lock right now.")


def _lock_state(t: turn.Turn, cams: security.Security, _arg: str | None) -> turn.Response:
    """Is the front door locked, and since when."""
    state = cams.lock_state()
    if state is None:
        return turn.speak(t, "I can't tell whether the front door is locked right now.")
    if state == "jammed":
        return turn.speak(t, "The front door lock says it's jammed. Check the door.")
    last = cams.events.last("front_door_lock", ("locked", "unlocked", "jammed"))
    since = f", since {_when(last['ts'])}" if last and last["event"] == state else ""
    return turn.speak(t, f"The front door is {state}{since}.")


def _lock_when(t: turn.Turn, cams: security.Security, arg: str | None) -> turn.Response:
    """When was the front door last locked (or unlocked), and by whom."""
    state = arg or "locked"
    last = cams.events.last("front_door_lock", (state,))
    if last is None:
        return turn.speak(t, f"I don't have a record of the front door being {state} yet.")
    when = f"{_when(last['ts'])}{_by(last['source'])}"
    return turn.speak(t, f"The front door was last {state} {when}.")


def _battery(t: turn.Turn, cams: security.Security, arg: str | None) -> turn.Response:
    """A lock or camera battery level."""
    what = arg or "garage"
    level = cams.battery(what)
    name = {"lock": "front door lock", "front_door": "doorbell"}.get(what, "garage camera")
    if level is None:
        return turn.speak(t, f"I can't read the {name} battery right now.")
    low = level < cams.cfg.low_battery
    return turn.speak(
        t,
        f"The {name} battery is at {level} percent"
        + (", so it needs charging soon." if low else "."),
    )


def _activity(t: turn.Turn, cams: security.Security, arg: str | None) -> turn.Response:
    """When a camera last saw someone."""
    return turn.speak(t, activity_reply(cams, arg or "front_door"))


def _show_camera(t: turn.Turn, cams: security.Security, arg: str | None) -> turn.Response:
    """Put a camera on the display."""
    if turn.B.pineda is None:
        return turn.speak(t, "I can't show cameras without the display.")
    camera = arg or "front_door"
    cams.show_camera(camera)
    return turn.speak(t, f"Here's {_CAMERA_NAMES[camera]}.", action="security_camera")


_ACTIONS: dict[str, Callable[[turn.Turn, security.Security, str | None], turn.Response]] = {
    "lock": _lock,
    "lock_state": _lock_state,
    "lock_when": _lock_when,
    "battery": _battery,
    "activity": _activity,
    "show_camera": _show_camera,
}


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer a lock or camera request.

    Args:
        t: The turn.

    Returns:
        The reply, or None for an action this skill doesn't know.
    """
    parsed = parse_security_request(t.transcript)
    if parsed is None:
        return None
    action, arg = parsed
    cams = turn.B.security
    if cams is None:
        return turn.speak(t, "I can't see the cameras or the lock from here.")
    log.info("Security: %s %s", action, arg or "")
    if action == "unlock":
        return turn.speak(t, "I can't unlock doors. Use the keypad or the Eufy app.")
    run = _ACTIONS.get(action)
    if run is None:
        return None
    try:
        return run(t, cams, arg)
    except (security.SecurityError, pineda.PinedaError) as e:
        log.warning("Security: %s failed: %s", action, e)
        return turn.speak(t, _SECURITY_DOWN)
