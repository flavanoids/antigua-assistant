"""What Antigua can do: "what can you do", "can you order pizza?"."""

from __future__ import annotations

import logging

from antigua_core import capabilities, turn
from antigua_core.intents import utility

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response:
    """Say what she can do, for this server.

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    return turn.speak(t, capabilities.help_text(turn.B))


def handle_capability(t: turn.Turn) -> turn.Response | None:
    """Answer "can you ...?" from the capability registry.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the registry has no answer.
    """
    asked = utility.parse_ability(t.transcript, weak=True)
    reply = capabilities.answer(asked[1], asked[0], turn.B) if asked else None
    log.info("Capability: %r -> %r", t.transcript, reply)
    return turn.speak(t, reply) if reply else None
