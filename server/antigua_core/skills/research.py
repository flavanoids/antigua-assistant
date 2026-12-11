"""Research mode: a question that needs several searches and reads (research.py).

One line now ("Let me look into that"), and the answer spoken when it's
ready, ~10-30 s later (user decision 2026-10-31). A quiet or phone turn
waits for it instead, since there's no speaker to come back to. One runs
at a time, under an hourly cap; past it, a quick search answers.
"""

from __future__ import annotations

import logging
from threading import Thread
from typing import Any

from antigua_core import netstatus, research, settings, turn, voices
from antigua_core.intents.research import parse
from antigua_core.skills import search

log = logging.getLogger("antigua_core")

# {"question": ...} while one runs.
running: dict[str, Any] = {}


def _can_run(t: turn.Turn) -> bool:
    return bool(
        turn.B.write_json is not None
        and t.language == "en"
        and netstatus.online()
        and settings.RESEARCH_ENABLED
    )


def _work(t: turn.Turn, question: str) -> research.Result:
    """Research it, and keep the answer (with its sources) in the chat history."""
    res = research.run(question, turn.B.write_json)
    log.info(
        "Research: %r in %.1fs (%s) steps=%s sources=%s answer=%r",
        question,
        res.seconds,
        res.kind,
        res.steps,
        res.sources,
        res.answer,
    )
    if turn.B.remember_exchange and t.conversation_id:
        # The sources ride along in the history, for "where's that from?"
        said = res.answer + (f" (Sources: {', '.join(res.sources)}.)" if res.sources else "")
        turn.B.remember_exchange(t.conversation_id, t.transcript, said)
    return res


def _answer_now(t: turn.Turn, question: str) -> turn.Response:
    running["question"] = question
    try:
        return turn.speak(t, _work(t, question).answer, action="research")
    finally:
        running.clear()


def _answer_later(t: turn.Turn, question: str) -> turn.Response:
    voice = voices.active().id  # the answer comes later, in the voice that took the question

    def background() -> None:
        voices.speak_for_turn(voice)
        try:
            turn.publish_audio(t, _work(t, question).answer)
        except Exception:  # nothing to answer to; logged
            log.exception("Research reply failed for %r", question)
        finally:
            running.clear()

    running["question"] = question
    Thread(target=background, daemon=True, name="research").start()
    return turn.speak(t, research.ack(question), action="research")


def start(t: turn.Turn, question: str) -> turn.Response | None:
    """Research ``question``: acknowledge now and answer later, or wait for a quiet turn.

    Args:
        t: The turn.
        question: What to research.

    Returns:
        The reply, or None when it can't run (the turn takes the quick path).
    """
    if not _can_run(t):
        return None
    if running:
        return turn.speak(
            t,
            "I'm still looking into the last thing you asked. I'll tell you as soon as I have it.",
        )
    if not research.allowed():
        log.info("Research: hourly cap reached; quick search for %r", question)
        return None
    log.info("Research: %r", question)
    if t.quiet or t.source == "phone":
        return _answer_now(t, question)
    return _answer_later(t, question)


def handle(t: turn.Turn) -> turn.Response | None:
    """Research a question asked for research ("look into ...", "research ...").

    Args:
        t: The turn.

    Returns:
        The reply, or None after grounding a quick search for the model.
    """
    question = parse(t.transcript)
    result = start(t, question) if question else None
    if result is None and question and settings.SEARCH_ENABLED:
        search.run_search(t, question, None)  # the quick path: one search, answered now
    return result
