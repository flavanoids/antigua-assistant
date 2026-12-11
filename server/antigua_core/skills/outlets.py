"""Smart plugs (the Christmas lights) through Home Assistant: on, off, later, "are they on?".

The plugs ride the security skill's Home Assistant connection (same
token). Their names are learned from Home Assistant at start-up and every
10 minutes, so a plug renamed or added there answers to its new name
without a restart.
"""

from __future__ import annotations

import logging
import time
from threading import Lock, Thread

from antigua_core import outlets as outlets_skill
from antigua_core import security as security_skill
from antigua_core import spoken, turn
from antigua_core.intents.outlets import name_of, parse_outlet_request

log = logging.getLogger("antigua_core")

_UNREACHABLE = "I can't reach the Christmas lights right now."
_RELEARN_S = 600
_HOUR_S = 3600


class _Plugs:
    """The current Outlets, and the one thread that keeps their names fresh."""

    def __init__(self) -> None:
        self.outlets: outlets_skill.Outlets | None = None
        self._lock = Lock()
        self._relearning = False

    def get(self) -> outlets_skill.Outlets | None:
        """The plugs, connected on first use; None without Home Assistant."""
        ha = getattr(turn.B.security, "ha", None)
        with self._lock:
            if self.outlets is None and ha is not None:
                self.outlets = outlets_skill.Outlets(ha)
                if self._relearning:
                    Thread(target=self.outlets.learn, daemon=True).start()
                else:
                    self._relearning = True
                    Thread(target=self._keep_names, daemon=True, name="outlet names").start()
            return self.outlets

    def _keep_names(self) -> None:
        while True:
            current = self.outlets
            if current is not None:
                current.learn()
            time.sleep(_RELEARN_S)


_plugs = _Plugs()


def reset() -> None:
    """Connect to the plugs afresh (a new backend) and learn their names now.

    So new plugs route from the first turn.
    """
    _plugs.outlets = None
    _plugs.get()


def _say_delay(s: int) -> str:
    if s % _HOUR_S == 0:
        h = s // _HOUR_S
        return "an hour" if h == 1 else f"{h} hours"
    m = s // 60
    return "a minute" if m == 1 else f"{m} minutes"


def status_reply(states: dict[str, str], said: str) -> str:
    """Say whether the plugs are on: yes, no, or which of them are.

    Args:
        states: Each plug's state ("on", "off", "unavailable"...), by entity id.
        said: How they were named ("the tree", "the Christmas lights").

    Returns:
        The answer.
    """
    be = "are" if said.endswith("s") else "is"  # "the tree" is two plugs
    on = [e for e, s in states.items() if s == "on"]
    if not any(s in ("on", "off") for s in states.values()):
        return f"I can't tell whether {said} {be} on right now."
    if len(on) == len(states):
        return f"Yes, {said} {be} on."
    if not on:
        return f"No, {said} {be} off."
    names = sorted({name_of(e) for e in on})
    plural = len(names) > 1 or names[0].endswith("s")
    return f"Only {spoken.join(names)} {'are' if plural else 'is'} on."


def _power(
    t: turn.Turn,
    plugs: outlets_skill.Outlets,
    ids: list[str],
    said: str,
    when: tuple[bool, int | None],
) -> turn.Response:
    """Turn the plugs on or off, now or after a delay (seconds)."""
    on, delay = when
    word = "on" if on else "off"
    if delay:
        plugs.later(ids, on, delay)
        return turn.speak(
            t, f"Okay, I'll turn {word} {said} in {_say_delay(delay)}.", action="outlets_later"
        )
    plugs.set(ids, on)
    return turn.speak(t, f"Turning {word} {said}.", action=f"outlets_{word}")


def handle(t: turn.Turn) -> turn.Response | None:
    """Turn plugs on or off (now or later), or say whether they're on.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_outlet_request(t.transcript)
    if parsed is None:
        return None
    action, ids, said, param = parsed
    plugs = _plugs.get()
    if plugs is None:
        return turn.speak(t, _UNREACHABLE)
    log.info("Outlets: %s %s %s", action, ids, param)
    try:
        if action == "status":
            return turn.speak(t, status_reply(plugs.states(ids), said))
        if action == "which":
            word = "on" if param else "off"
            return turn.speak(
                t,
                f"Which ones? Say turn {word} the tree, or turn {word} all the Christmas lights.",
                action="outlets_which",
            )
        return _power(t, plugs, ids, said, param)
    except security_skill.SecurityError as e:
        log.warning("Outlets: %s failed: %s", action, e)
        return turn.speak(t, _UNREACHABLE)
