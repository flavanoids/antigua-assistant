"""Remembering for the household: notes ("Sam took his vitamins"), facts, preferences, forgetting.

Every "remember ..." passes the household-memory guard first: a lasting
fact, an allowlisted preference, a behavior request (kept for review,
never applied) or a dated note for a person. When it can't tell who a
note is for, it asks, and the next turn ("for Sam") is the answer.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from antigua_core import focus, household, household_memory, settings, turn
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents import memory as memory_intents
from antigua_core.intents.memory import (
    extract_query_person,
    extract_remember_person,
    needs_medicine_detail,
    parse_forget_content,
    parse_remember_request,
)
from antigua_core.stores import MEMORY_TAGS

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger("antigua_core")

# A question waiting for its answer ("who is this for?"): conv -> {fact, expires, ...};
# fact is the note, or what was asked (_ASKED_* below).
_pending_memories = ExpiringMap("pending_memories")
# What was just remembered, so "that's wrong" / "forget that" mean it: conv -> {topic, expires}.
last_topic = ExpiringMap("last_memory_topic")

_ANSWER_WINDOW_S = 60
_TOPIC_TTL_S = 300
_ASKED_FORGET_LAST = "__forget_last__"
_ASKED_FORGET_CONTENT = "__forget_content__"
_ASKED_FACT = "__fact__"
_ASKED_MEDICINE_QUERY = "__medicine_query__"
_ASKED_MEDICINE_DETAILS = "__medicine_details__"
_TOOK_RE = re.compile(r"^took\s+(?:his|her|my|the)?\s*", re.IGNORECASE)


def _clock(timestamp: str) -> str:
    return datetime.fromisoformat(timestamp).strftime("%-I:%M %p")


def _ask(t: turn.Turn, pending: dict[str, Any], reply: str) -> str:
    """Hold what's being asked about for the next turn, and return the question."""
    _pending_memories[t.conversation_id] = {**pending, "expires": time.time() + _ANSWER_WINDOW_S}
    return reply


def _remembered(t: turn.Turn, topic: str) -> None:
    """Make what was just saved the thing "that" means next."""
    last_topic[t.conversation_id] = {"topic": topic, "expires": time.time() + _TOPIC_TTL_S}
    focus.set("memory", "", topic, "memory")  # private: never a search's subject


def _answer_medicine_query(person: str) -> str:
    """Answer "did Sam take his medicine?" from today's notes."""
    entries = turn.B.memory_store.query_today(person)
    medicine = [e for e in entries if any(kw in e["raw"].lower() for kw in MEMORY_TAGS["medicine"])]
    if not medicine:
        return f"No, I don't have any medicine recorded for {person} today."
    latest = max(medicine, key=lambda x: x["timestamp"])
    what = _TOOK_RE.sub("", latest["raw"])  # "took his vitamins" -> "vitamins"
    return f"Yes — {person} took {what} at {_clock(latest['timestamp'])} today."


def _save_memory(t: turn.Turn, person: str, fact: str) -> str:
    """Save a dated note for ``person``; a vague "took my medicine" asks which one."""
    entry = turn.B.memory_store.add(person, fact)
    if entry is None:
        return f"I already noted that {person} {fact}."
    if needs_medicine_detail(fact):
        log.info("Medicine detail pending for conv %s: %s", t.conversation_id, fact)
        pending = {"fact": _ASKED_MEDICINE_DETAILS, "entry_id": entry["id"], "person": person}
        return _ask(t, pending, "What medicine did you take specifically?")
    _remembered(t, fact)
    log.info("Memory saved: %s — %s", person, fact)
    saved = {
        "id": entry["id"],
        "person": person,
        "raw": fact,
        "tags": entry.get("tags", []),
        "permanent": entry.get("permanent", False),
    }
    settings.mqtt_publish("antigua/memory", {"action": "save", "entry": saved})
    return f"Got it. I'll remember {person} {fact} at {_clock(entry['timestamp'])}."


def _save_fact(
    t: turn.Turn, person: str | None, fact: str, decision: household_memory.Decision
) -> str:
    """Save a lasting household fact, in the speaker's words but third person.

    The file is shared, so "I" would mean nobody.
    """
    text = household_memory.third_person(fact, person) if person else fact
    return household_memory.store().add_fact(text, person, t.transcript, decision)


def _reply(t: turn.Turn, reply: str) -> turn.Response:
    return turn.speak(t, reply, expects_reply=turn.asks(reply))


def _note_or_ask(t: turn.Turn, fact: str) -> turn.Response:
    """A dated note: for whoever was named, else the speaker, else ask who."""
    # An explicit "for <name>" always wins; speaker ID only fills in when the
    # transcript itself doesn't say who this is for.
    person = extract_remember_person(t.transcript) or t.speaker
    if person:
        return _reply(t, _save_memory(t, person, fact))
    log.info("Memory pending disambiguation for conv %s: %s", t.conversation_id, fact)
    return _reply(t, _ask(t, {"fact": fact}, f"Who am I remembering this for{household.choice()}?"))


def handle_save(t: turn.Turn) -> turn.Response | None:
    """Remember something: a note, a household fact, or a preference.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    fact = parse_remember_request(t.transcript)
    if fact is None:
        return None
    decision = household_memory.classify_remember(fact, t.speaker, turn.B.classify_memory)
    log.info("Remember: %r -> %s (%s)", fact, decision.kind, decision.reason)
    hm = household_memory.store()
    if decision.kind in ("proposal", "refused"):
        return turn.speak(t, hm.propose(fact, t.speaker, decision))
    if decision.kind == "pref":
        return turn.speak(t, hm.apply_pref(decision, t.transcript, t.speaker))
    if decision.kind != "fact":
        return _note_or_ask(t, fact)
    named = extract_remember_person(t.transcript)
    if household_memory.first_person(fact) and not (t.speaker or named):
        pending = {"fact": _ASKED_FACT, "text": fact, "decision": decision}
        return turn.speak(
            t, _ask(t, pending, f"Who's that about{household.choice()}?"), expects_reply=True
        )
    return turn.speak(t, _save_fact(t, t.speaker or named, fact, decision))


def handle_household(t: turn.Turn) -> turn.Response:
    """Read out the household file ("what do you remember about us?").

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    return turn.speak(t, household_memory.store().summary())


def handle_pref(t: turn.Turn) -> turn.Response | None:
    """Apply an allowlisted preference said without "remember" ("speak English again").

    Args:
        t: The turn.

    Returns:
        The reply, or None when it isn't one.
    """
    decision = household_memory.parse_pref(t.transcript, t.speaker, lasting_only=True)
    if decision is None:
        return None
    if decision.kind == "refused":
        return turn.speak(t, household_memory.store().propose(t.transcript, t.speaker, decision))
    return turn.speak(t, household_memory.store().apply_pref(decision, t.transcript, t.speaker))


def _forget_content(person: str, keyword: str, *, delete_all: bool) -> str:
    deleted = turn.B.memory_store.delete_by_content(person, keyword, delete_all)
    if not deleted:
        return f"I don't have any memories about {keyword} for {person}."
    log.info(
        "Forget-content: deleted %d entries for %s matching '%s'", len(deleted), person, keyword
    )
    if delete_all:
        return f"Done, I've forgotten {len(deleted)} memories about {keyword} for {person}."
    return f"Done, I've forgotten that {person} {deleted[0]['raw']}."


def _forget_last(person: str) -> str:
    deleted = turn.B.memory_store.delete_last(person)
    if deleted:
        return f"Done, I've forgotten that {person} {deleted['raw']}."
    return f"I don't have anything recent to forget for {person}."


def handle_forget_content(t: turn.Turn) -> turn.Response | None:
    """Forget notes or household facts about something ("forget that Sam likes olives").

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    parsed = parse_forget_content(t.transcript)
    if parsed is None:
        return None
    keyword, delete_all = parsed
    # Household facts and learned recipes are shared, so nobody needs naming.
    shared = household_memory.store().forget(keyword, t.transcript, t.speaker)
    if shared:
        return turn.speak(t, shared)
    person = extract_query_person(t.transcript) or t.speaker
    if person:
        return _reply(t, _forget_content(person, keyword, delete_all=delete_all))
    log.info(
        "Forget-content pending for conv %s: keyword=%s all=%s",
        t.conversation_id,
        keyword,
        delete_all,
    )
    pending = {"fact": _ASKED_FORGET_CONTENT, "keyword": keyword, "delete_all": delete_all}
    return _reply(t, _ask(t, pending, f"Forget whose memory{household.choice()}?"))


def handle_forget_last(t: turn.Turn) -> turn.Response | None:
    """Forget the last note ("forget that", "that's wrong" just after saving one).

    Args:
        t: The turn.

    Returns:
        The reply, or None when "that's wrong" is about an answer, not a note.
    """
    if memory_intents.is_correction_only(t.transcript) and t.conversation_id not in last_topic:
        return None
    person = extract_query_person(t.transcript) or t.speaker
    if person:
        return _reply(t, _forget_last(person))
    return _reply(
        t, _ask(t, {"fact": _ASKED_FORGET_LAST}, f"Forget whose last memory{household.choice()}?")
    )


def handle_medicine_query(t: turn.Turn) -> turn.Response:
    """Answer "did Sam take his medicine today?", or ask who.

    Args:
        t: The turn.

    Returns:
        The reply.
    """
    person = extract_query_person(t.transcript) or t.speaker
    if person:
        log.info("Medicine query answered directly for %s", person)
        return _reply(t, _answer_medicine_query(person))
    log.info("Medicine query pending for conv %s", t.conversation_id)
    return _reply(t, _ask(t, {"fact": _ASKED_MEDICINE_QUERY}, f"Who{household.choice()}?"))


def _medicine_details(t: turn.Turn, person: str, pending: dict[str, Any]) -> str:
    """Put "which medicine" into the note just saved."""
    said = t.transcript.strip().rstrip(".,!?'\"")
    if not re.match(r"^took\s+", said, re.IGNORECASE):
        said = f"took {said}"
    entry = turn.B.memory_store.update_raw(pending["entry_id"], said)
    if not entry:
        return "Sorry, I couldn't update that memory."
    _remembered(t, entry["raw"])
    return f"Got it. I'll remember {person} {entry['raw']} at {_clock(entry['timestamp'])}."


_ANSWERS: dict[str, Callable[[turn.Turn, str, dict[str, Any]], str]] = {
    _ASKED_FORGET_LAST: lambda _t, person, _p: _forget_last(person),
    _ASKED_FORGET_CONTENT: lambda _t, person, p: _forget_content(
        person, p.get("keyword", ""), delete_all=p.get("delete_all", False)
    ),
    _ASKED_FACT: lambda t, person, p: _save_fact(t, person, p["text"], p["decision"]),
    _ASKED_MEDICINE_QUERY: lambda _t, person, _p: _answer_medicine_query(person),
    _ASKED_MEDICINE_DETAILS: _medicine_details,
}


def _person_named(text: str) -> str | None:
    m = household.people()["reply"].match(text)
    return (household.canonical(m.group(1)) if m else None) or extract_remember_person(text)


def handle_pending(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the answer to "who is this for?" (or "which medicine?").

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing was asked or no
        one is named.
    """
    pending = _pending_memories.get(t.conversation_id)
    if not (isinstance(pending, dict) and time.time() < pending["expires"] and t.transcript):
        return None
    person = _person_named(t.transcript)
    if not person:
        return None
    del _pending_memories[t.conversation_id]
    answer = _ANSWERS.get(pending["fact"])
    reply = answer(t, person, pending) if answer else _save_memory(t, person, pending["fact"])
    return _reply(t, reply)
