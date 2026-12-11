"""Who is home: "is Sam home?", "who's here?"."""

from __future__ import annotations

from antigua_core import presence as presence_skill
from antigua_core import turn


def handle(t: turn.Turn) -> turn.Response:
    """Say who is home, or whether one person is.

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    who = presence_skill.parse_presence_query(t.transcript)
    return turn.speak(t, presence_skill.query_reply(who, turn.B.presence))
