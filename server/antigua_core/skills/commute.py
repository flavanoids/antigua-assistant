"""Drive times and directions ("how long to the airport", "how's traffic downtown").

A name that fits several places asks which ("Which Mel's Diner?"), and
the next turn picks one.
"""

from __future__ import annotations

import logging
import time

from antigua_core import commute as commute_skill
from antigua_core import turn
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents.commute import parse_commute_request

log = logging.getLogger("antigua_core")

# "Which Mel's Diner?" waiting for its answer: conv -> {options, kind, expires}.
_pending_commute = ExpiringMap("pending_commute")
_ANSWER_WINDOW_S = 60
_NO_DIRECTIONS = "I couldn't get directions right now."


def _reply(t: turn.Turn, reply: commute_skill.Reply) -> turn.Response:
    """Speak the answer, or ask which place and hold the options."""
    log.info("Commute: %s", reply.text)
    if reply.pending:
        _pending_commute[t.conversation_id] = {
            **reply.pending,
            "expires": time.time() + _ANSWER_WINDOW_S,
        }
        return turn.ask(t, reply.text)
    return turn.speak(t, reply.text)


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer a drive-time or traffic question.

    Args:
        t: The turn.

    Returns:
        The reply, or None when there's no such place nearby (the model answers).
    """
    req = parse_commute_request(t.transcript)
    if turn.B.commute is None or req is None:
        return None
    asked_at = time.time()
    try:
        reply = turn.B.commute.answer(req)
    except Exception:  # a failed lookup is said, never guessed
        log.exception("Commute failed")
        return turn.speak(t, _NO_DIRECTIONS)
    if reply is not None:
        return _reply(t, reply)
    if getattr(getattr(turn.B.commute, "photon", None), "failed_at", 0) >= asked_at:
        # The place search was down, not empty: left to the model, she made
        # up a drive time ("About 25 minutes", 2026-12-08).
        return turn.speak(t, "I couldn't look that place up right now. Try me again in a minute.")
    return None


def handle_pending(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the answer to "which one?", if it names one.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing was asked, this is
        a new trip question, or it names none of them.
    """
    pending = _pending_commute.pop(t.conversation_id, None)
    if not (isinstance(pending, dict) and time.time() < pending["expires"] and t.transcript):
        return None
    if turn.B.commute is None or parse_commute_request(t.transcript):
        return None
    try:
        reply = turn.B.commute.choose(pending, t.transcript)
    except Exception:  # a failed lookup is said, never guessed
        log.exception("Commute choice failed")
        return turn.speak(t, _NO_DIRECTIONS)
    return _reply(t, reply) if reply is not None else None
