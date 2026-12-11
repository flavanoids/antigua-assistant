"""Repeat after me: say their line back, word for word, in the language they said it."""

from __future__ import annotations

import time

from antigua_core import clean, turn
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents.repeat import parse_repeat

# conv -> expires: "repeat after me" said alone, the line still to come.
_pending_repeat = ExpiringMap("pending_repeat")
_REPEAT_WINDOW_S = 30


def _say_back(t: turn.Turn, line: str) -> turn.Response:
    """Say their line back as they said it.

    Never translated, and never anything the clean-reply screen would stop.
    """
    if clean.suggestive(line, line):
        return turn.speak(t, clean.MISHEARD_ES if t.language == "es" else clean.MISHEARD)
    return turn.speak(t, line, action="repeat", say_lang=t.language)


def handle(t: turn.Turn) -> turn.Response | None:
    """Say back "repeat after me: <line>", or wait for the line.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    line = parse_repeat(t.transcript)
    if line is None:
        return None
    if line:
        return _say_back(t, line)
    _pending_repeat[t.conversation_id] = time.time() + _REPEAT_WINDOW_S
    return turn.ask(t, "Go ahead.", action="repeat")


def handle_pending(t: turn.Turn) -> turn.Response | None:
    """Say back the line that follows "repeat after me", if one was waited for.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing was waited for.
    """
    expires = _pending_repeat.pop(t.conversation_id, None)
    if not isinstance(expires, float) or time.time() > expires or not t.transcript.strip():
        return None
    return _say_back(t, t.transcript.strip())
