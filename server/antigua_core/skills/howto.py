"""How-to guides ("walk me through cutting out drywall"), run like a recipe.

A household guide is written from web pages (howto.py), then read step by
step by the cooking session and shown on the kiosk.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from antigua_core import howto, recipe_session, turn
from antigua_core.skills import recipe

log = logging.getLogger("antigua_core")

# The last how-to question the model answered ({"q", "at"}), so "walk me
# through it" right after means that one.
last_question: dict[str, Any] = {}
_FOLLOW_S = 600


def _guide(question: str) -> str:
    """Write the guide and open it as a session; the reply to say."""
    try:
        guide = howto.build(question, turn.B.write_json)
    except howto.HowtoError as e:
        return str(e)
    except Exception:  # said, never crashed on
        log.exception("Howto failed for %r", question)
        return "Sorry, I couldn't put that guide together."
    _, reply = recipe_session.start(guide.title, [guide])
    log.info(
        "Howto: %r from %s, %d steps, caution=%s",
        guide.title,
        guide.source,
        len(guide.steps),
        bool(guide.caution),
    )
    reply_text: str = reply
    return reply_text


def handle(t: turn.Turn) -> turn.Response | None:
    """Write and start a how-to guide ("walk me through replacing a faucet").

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    if turn.B.write_json is None:
        return None
    fresh = time.time() - last_question.get("at", 0) < _FOLLOW_S
    last = last_question.get("q") if fresh and recipe_session.current() is None else None
    question = howto.parse_request(t.transcript, last)
    if question is None:
        return None
    last_question.clear()
    log.info("Howto: %r -> %r", t.transcript, question)
    streamed = t.language == "en"
    if streamed:  # searching, reading and writing take a while
        turn.publish_audio(t, "Give me a moment to put that together.")
    reply = _guide(question)
    if not streamed:
        return recipe.recipe_reply(turn.speak(t, reply))
    turn.publish_audio(t, reply)
    return recipe.recipe_reply(turn.resp(t, reply, None, streaming=True))
