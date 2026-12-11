"""An honest "I can't do that yet" for commands she has no skill for."""

from __future__ import annotations

import logging

from antigua_core import chat, turn
from antigua_core.intents import utility

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response | None:
    """Say which of the asked things she can't do, instead of pretending.

    Args:
        t: The turn.

    Returns:
        The reply, or None in a conversation (talk, not commands: "set me
        straight" isn't a request) or when no reply fits.
    """
    if chat.active(t.conversation_id):
        return None
    reply = utility.unsupported_reply(t.transcript)
    if reply is None:
        return None
    log.info("Unsupported: %r -> %r", t.transcript, reply)
    return turn.speak(t, reply)
