"""People in roles, and people just mentioned (roles.py).

"Who is the president of France", "Obama's wife", "who wrote Dune": the
person in the role, from Wikidata, as grounding for the model's answer.
"Show me the CEO of Anthropic" also puts up their card. "Show me Harry"
means the Harry just mentioned. Every reply's names are noted, so a he/she
question right after means whoever it named.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import TimeoutError as FuturesTimeout
from threading import Thread
from typing import TYPE_CHECKING, Any

from antigua_core import roles, settings, turn, turn_timing
from antigua_core.skills import knowledge, memory, news

if TYPE_CHECKING:
    from antigua_core.knowledge import Topic

log = logging.getLogger("antigua_core")

_ROUTES = ("llm", "search", "knowledge")  # only what no skill claimed
_PRONOUN_RE = re.compile(r"\b(?:he|she|him|her|his|hers|they|them|their)\b", re.IGNORECASE)
_NAMES_CHECKED = 4
_KEY_LEN = 4  # words of the role's subject this long or more must be in the article
_NO_CARD = {
    "no_article": "I couldn't find a photo of them to put up.",
    "not_person": "I don't have a card for that one.",
    "display": "The display isn't answering, so I can't put them up right now.",
}

# The first person the latest reply named ({"name", "at"}), for "how old is he".
_last_named: dict[str, Any] = {}


class _Client:
    """The Wikidata roles client, made on first use (it needs the knowledge backend)."""

    def __init__(self) -> None:
        self.roles: roles.Roles | None = None

    def get(self) -> roles.Roles:
        if self.roles is None:
            self.roles = roles.Roles(turn.B.knowledge)
        return self.roles


_client = _Client()


def note_named(t: turn.Turn, reply: str | None) -> None:
    """Note the people a reply names, for "show me Harry" and "how old is he" next.

    Args:
        t: The turn the reply answered.
        reply: The reply.
    """
    names = roles.names_in(reply or "")
    for n in names:
        roles.note(n)
    if names and not (knowledge.last_topic and knowledge.last_topic.get("at", 0) >= t.started):
        _last_named.update(name=names[0], at=time.time())


def _other_followup_waiting(t: turn.Turn) -> bool:
    """Headlines or a memory just discussed have their own he/she follow-ups."""
    for stash in (news.last_items, memory.last_topic):
        other = stash.get(t.conversation_id)
        if isinstance(other, dict) and other.get("expires", 0) > time.time():
            return True
    return False


def named_subject(t: turn.Turn) -> Topic | None:
    """The person a he/she question means, after a reply that named them in passing.

    Args:
        t: The turn.

    Returns:
        Their article, made the subject, or None.
    """
    if not _last_named or not _PRONOUN_RE.search(t.transcript or "") or turn.B.knowledge is None:
        return None
    if _other_followup_waiting(t):
        return None
    if knowledge.last_topic and knowledge.last_topic.get("at", 0) >= _last_named["at"]:
        return None
    if time.time() - _last_named["at"] > settings.KNOWLEDGE_TOPIC_TTL:
        return None
    name = _last_named.pop("name")
    _last_named.clear()
    try:
        topic: Topic | None = turn.B.knowledge.lookup(name, who="person")
    except Exception:  # no subject; the model answers as it would
        log.info("Knowledge: lookup of %r failed", name, exc_info=True)
        return None
    if topic is not None:
        log.info("Knowledge: %r is about %s, just named", t.transcript, topic.title)
        knowledge.focus_person(topic)
    return topic


def after_reply(t: turn.Turn, response: str) -> None:
    """Hand the finished answer to a turn that wants it (a role nobody in Wikidata holds).

    Args:
        t: The turn.
        response: The answer the model gave.
    """
    if t.after_reply is not None:
        Thread(target=t.after_reply, args=(response,), daemon=True, name="after-reply").start()


def _eligible(t: turn.Turn, route: str) -> bool:
    return route in _ROUTES and turn.B.knowledge is not None and t.language == "en"


def _no_card(t: turn.Turn, why: str) -> None:
    """Say so when "show me" can't: an answer and silence on the screen reads as a bug."""
    log.info("Profile: no card (%s) for %r", why, t.transcript)
    turn.publish_audio(t, _NO_CARD[why])


def _show_or_say(t: turn.Turn, topic: Topic, kicker: str = "") -> None:
    shown = knowledge.show_profile(topic, kicker)
    if not shown:
        _no_card(t, "not_person" if shown is None else "display")


def _resolve(t: turn.Turn, ask: roles.Ask) -> roles.Answer | None:
    try:
        future = knowledge.roles_pool.submit(_client.get().resolve, ask)
        answer: roles.Answer | None = future.result(timeout=knowledge.ROLES_DEADLINE)
    except FuturesTimeout:
        log.warning(
            "Roles: Wikidata took over %.0fs for %r; search answers",
            knowledge.ROLES_DEADLINE,
            t.transcript,
        )
        return None
    except Exception as e:  # search answers
        log.warning("Roles: %r failed: %s", t.transcript, e, exc_info=True)
        return None
    return answer


def _article(answer: roles.Answer) -> Topic | None:
    """The article Wikidata named for the answer (the group's, or the main person's)."""
    main = answer.main()
    title = answer.thing_title if answer.group else (main.title or main.name) if main else ""
    if not title:
        return None
    try:
        topic: Topic | None = turn.B.knowledge.by_title(title)
        if topic is None:
            topic = turn.B.knowledge.lookup(title, who="group" if answer.group else "person")
    except Exception as e:  # answered without the article
        log.info("Roles: no article for %s: %s", title, e, exc_info=True)
        return None
    return topic


def _person_from_reply(t: turn.Turn, reply: str, ask: roles.Ask) -> None:
    """Make the person a search answer named for a role the subject, if their article bears it out.

    A Tricia Smith whose article never mentions Anthropologie is someone
    else. On the display too, if asked.
    """
    thing = roles.fold(ask.thing)
    keys = [w[:6] for w in thing.split() if len(w) >= _KEY_LEN]
    for name in roles.names_in(reply)[:_NAMES_CHECKED]:
        folded = roles.fold(name)
        if folded in thing or thing in folded:
            continue
        try:
            topic = turn.B.knowledge.lookup(name, who="person")
        except Exception:  # try the next name
            log.info("Roles: lookup of %r failed", name, exc_info=True)
            continue
        if topic is None:
            continue
        text = roles.fold(f"{topic.title} {topic.description} {topic.lead}")
        if keys and not any(k in text for k in keys):
            log.info("Roles: %s's article doesn't mention %s; not them", topic.title, ask.thing)
            continue
        knowledge.focus_person(topic)
        log.info("Roles: %s of %s -> %s (from the answer)", ask.role, ask.thing, topic.title)
        if ask.show:
            _show_or_say(t, topic)
        return
    if ask.show:
        _no_card(t, "no_article")


def grounds_role(t: turn.Turn, route: str) -> bool:
    """Ground a role question ("who is the president of France") in Wikidata.

    Not in Wikidata ("the CEO of Anthropology"): search answers, and whoever
    it names becomes the subject; a who-was ("Frida Kahlo's husband") keeps
    its article instead.

    Args:
        t: The turn.
        route: Where the turn was routed.

    Returns:
        True when the turn now carries the holders as grounding, for the
        model to answer as the "role" route.
    """
    ask = roles.parse(t.transcript) if _eligible(t, route) else None
    if ask is None:
        return False
    answer = _resolve(t, ask)
    if answer is None or not answer.people:
        if route != "knowledge":
            log.info("Roles: %s of %s not in Wikidata; the answer names them", ask.role, ask.thing)
            t.after_reply = lambda reply: _person_from_reply(t, reply, ask)
        return False
    turn_timing.set_route("role")
    for h in answer.people:
        roles.note(h.name, h.qid)
    topic = _article(answer)
    if topic is not None:
        knowledge.focus_person(topic)
    if ask.show:
        if topic is not None:
            Thread(
                target=_show_or_say,
                args=(t, topic, answer.kicker()),
                daemon=True,
                name="profile-card",
            ).start()
        else:
            t.after_reply = lambda _reply: _no_card(t, "no_article")
    holders = [h.name for h in answer.people][:6]
    log.info("Roles: %s of %s -> %s (%s)", ask.role, answer.thing, holders, answer.relation)
    t.extra_context = t.grounding = answer.context()
    t.max_tokens = settings.KNOWLEDGE_FOLLOWUP_MAX_TOKENS
    return True


def handle_show(t: turn.Turn, route: str) -> turn.Response | None:
    """Show a person's card: "show me Harry" means the Harry just mentioned.

    Else whoever Wikipedia knows by that name.

    Args:
        t: The turn.
        route: Where the turn was routed.

    Returns:
        The reply, or None when it isn't a person or a group (not ours).
    """
    if route == "knowledge" or not _eligible(t, route) or roles.parse(t.transcript) is not None:
        return None
    name = roles.parse_show_name(t.transcript)
    if not name:
        return None
    hits = roles.recall(name)
    full = hits[0][0] if hits else name
    try:
        topic = turn.B.knowledge.lookup(full, who="person")
    except Exception as e:  # not ours; routing goes on
        log.info("Show person: no article for %r: %s", full, e, exc_info=True)
        return None
    shown = knowledge.show_profile(topic) if topic is not None else None
    if topic is None or shown is None:
        return None
    turn_timing.set_route("profile_display")
    knowledge.focus_person(topic)
    if not shown:
        return turn.speak(t, "I can't show that on the display right now.")
    return turn.speak(t, f"Here's {re.sub(r' [(].*$', '', topic.title)}.", action="profile_display")
