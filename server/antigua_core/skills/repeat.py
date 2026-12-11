"""Say the last reply again ("what did you say", "say that again")."""

from __future__ import annotations

import time
from dataclasses import dataclass

from antigua_core import turn

_WINDOW_S = 600  # older than ten minutes, "repeat that" has nothing to repeat


@dataclass
class _LastReply:
    text: str = ""
    at: float = 0.0


_last = _LastReply()


def note_said(text: str) -> None:
    """Remember a reply that was spoken, for "repeat that".

    Args:
        text: The reply.
    """
    _last.text, _last.at = text, time.time()


def handle(t: turn.Turn) -> turn.Response:
    """Repeat the last reply, if there was one lately.

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    if not _last.text or time.time() - _last.at > _WINDOW_S:
        return turn.speak(t, "I haven't said anything lately.")
    return turn.speak(t, _last.text)
