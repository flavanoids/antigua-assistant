"""The Govee lights: on, off, brightness, color, color temperature."""

from __future__ import annotations

import logging
from threading import Thread

from antigua_core import turn
from antigua_core.intents.govee import parse_govee_request

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response | None:
    """Change the lights; the reply doesn't wait for them.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_govee_request(t.transcript)
    if parsed is None:
        return None
    action, aliases, spoken_name, param = parsed
    if turn.B.home is None or not turn.B.home.govee_available():
        return turn.speak(t, "I can't control the lights right now.")
    Thread(target=turn.B.home.govee, args=(action, aliases, param), daemon=True).start()
    if action == "power":
        reply = f"Turning {'on' if param else 'off'} {spoken_name}"
    elif action in ("color", "temperature"):
        reply = f"Setting {spoken_name} to {param[0]}"
    else:
        reply = f"Setting {spoken_name} to {param} percent"
    log.info("Govee: %s %s param=%s", action, aliases, param)
    return turn.speak(t, reply, action=f"govee_{action}")
