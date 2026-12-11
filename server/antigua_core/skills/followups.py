"""Follow-up questions answered from what was just being talked about.

A question while cooking ("can I use a hand mixer?") is grounded in the
recipe on the stove, not the model's memory of cheesecake; "was she
married?" after a biography is grounded in that article. Each check
grounds the turn and returns True; the model then answers it.
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING

from antigua_core import conversation_state, focus, recipe_session, settings, turn
from antigua_core.intents.knowledge import is_household_question, is_knowledge_followup
from antigua_core.intents.memory import extract_query_person
from antigua_core.recipe import EQUIPMENT_RE
from antigua_core.recipe_subs import core_name
from antigua_core.skills import memory, news, people, timers
from antigua_core.skills.knowledge import last_topic

if TYPE_CHECKING:
    from antigua_core.recipe_session import CookSession

log = logging.getLogger("antigua_core")

_FOLLOWUP_ROUTES = ("llm", "search", "memory_query")
_COOKING_STAGES = ("ingredients", "steps", "finished")
_NEWER_BY_S = 300  # headlines/memory newer than the subject by this much take "tell me more"


def sweep_topics() -> None:
    """Expire the topic state a turn reads before routing (run per turn too)."""
    now = time.time()
    for stash in (
        memory.last_topic,
        news.last_items,
        conversation_state.languages,
        conversation_state.speakers,
    ):
        stash.sweep(now)
    timers.forget_stale(now)
    if last_topic and now - last_topic["at"] > settings.KNOWLEDGE_TOPIC_TTL:
        last_topic.clear()


# A free-form question while cooking ("can I use a hand mixer?", "why do I
# need a water bath?") is answered from the recipe being cooked, not from the
# model's memory of cheesecake. These decide which turns count as one.
_RECIPE_Q_TOOL_RE = re.compile(
    r"\b(?:mixers?|whisks?|pans?|pots?|ovens?|stoves?|stovetops?|microwaves?|"
    r"air\s+fryers?|blenders?|foils?|parchments?|bowls?|spatulas?|thermometers?|"
    r"graters?|strainers?|colanders?|racks?|baths?)\b",
    re.IGNORECASE,
)
_RECIPE_Q_VOCAB_RE = re.compile(
    r"\b(?:don(?:e|eness)|ready|burn(?:ed|ing|s)?|overcook(?:ed|ing|s)?|"
    r"undercook(?:ed|ing|s)?|jiggl\w*|golden|browned|brown(?:ed|ing|s)?|"
    r"thicken\w*|thick(?:er|ness)?|thin(?:ner)?|runny|lumpy|curdl\w*|"
    r"crack(?:ed|ing|s)?|risen|rises?|rose|sink(?:ing|s)?|sets?|bake[sd]?|baking|"
    r"simmer(?:ed|ing|s)?|boil(?:ed|ing|s)?|whisk(?:ed|ing|s)?|fold(?:ed|ing|s)?|"
    r"beat(?:en|ing|s)?|mix(?:ed|ing|es)?|knead(?:ed|ing|s)?|chill(?:ed|ing|s)?|"
    r"freez(?:e|es|ing)|froze|frozen|reheat(?:ed|ing|s)?|leftovers?|ahead|"
    r"substitut\w*|instead|skip(?:ping|ped|s)?|vegan|gluten|dairy)\b"
    # "store" alone is the grocery; "can I store it"/"store the leftovers" is
    # a recipe question, so it needs the food right after it.
    r"|\bstor(?:e|es|ing)\b[^a-z]{0,3}\b(?:it|this|that|them|leftovers?)\b"
    r"|\b(?:it|this|that|them|leftovers?)\b[^a-z]{0,3}\bstor(?:e|es|ing)\b",
    re.IGNORECASE,
)
# A pronoun about the food: "is it supposed to jiggle", "can I make it ahead".
_RECIPE_Q_SHAPE_RE = re.compile(
    r"\b(?:can|could|should)\s+i\b.{0,30}\b(?:it|this|that|them)\b"
    r"|\b(?:is|are|do|does|will|would|should)\s+(?:it|this|that|they)\b.{0,30}?"
    r"\b(?:supposed|done|ready|look|looks|like|enough|okay|alright|fine|safe|raw)\b",
    re.IGNORECASE,
)
# Never recipe questions, whatever the vocabulary touches on.
_RECIPE_Q_NEVER_RE = re.compile(
    r"\b(?:timers?|alarms?|reminders?|laundry|dish(?:es|washer)|weather|traffic|news|"
    r"games?|movies?|songs?|shows?|school|meeting|appointment|package|delivery|"
    r"phone|email|trash|garbage)\b",
    re.IGNORECASE,
)


def _names_an_ingredient(text: str, session: CookSession) -> bool:
    """It names something the recipe uses: an ingredient or a swap, singular or plural."""
    words = " " + re.sub(r"[^a-z0-9]+", " ", text.lower()) + " "
    for ing in session.recipe.ingredients:
        name = core_name(ing)
        if name and any(f" {form} " in words for form in {name, name + "s", name + "es"}):
            return True
    return any(short and f" {short} " in words for short in session.swaps.values())


def _looks_recipe_question(text: str, session: CookSession) -> bool:
    """Overheard in the kitchen, is this about the thing on the stove?"""
    patterns = (_RECIPE_Q_TOOL_RE, _RECIPE_Q_VOCAB_RE, _RECIPE_Q_SHAPE_RE, EQUIPMENT_RE)
    if any(p.search(text) for p in patterns):
        return True
    return _names_an_ingredient(text, session)  # "what if I don't have any sour cream?"


def _cooking(t: turn.Turn, route: str) -> CookSession | None:
    """The session being cooked, when this turn could be a question about it."""
    session = recipe_session.current()
    if turn.B.recipes is None or session is None or not t.transcript:
        return None
    if session.stage not in _COOKING_STAGES or route not in _FOLLOWUP_ROUTES:
        return None
    return None if _RECIPE_Q_NEVER_RE.search(t.transcript) else session


def recipe_question(t: turn.Turn, route: str) -> bool:
    """Ground a free-form question asked while cooking in the whole recipe.

    Args:
        t: The turn.
        route: Where the turn was routed.

    Returns:
        True when this turn is one (the model answers it).
    """
    session = _cooking(t, route)
    if session is None:
        return False
    # A knowledge subject discussed more recently than the last recipe turn
    # wins "tell me more" and "what did she say" (same precedence as news).
    sweep_topics()
    if (
        last_topic
        and last_topic["at"] > session.at
        and is_knowledge_followup(t.transcript, last_topic["topic"].title, t.language)
    ):
        return False
    if not _looks_recipe_question(t.transcript, session):
        return False
    t.extra_context = t.grounding = session.question_context()
    t.grounding_mode = "recipe"
    t.max_tokens = settings.RECIPE_QA_MAX_TOKENS
    recipe_session.save(session)  # a long Q&A stretch mustn't expire the cook
    log.info("recipe_question: %r", t.transcript)
    return True


def _newer_followup_waiting(t: turn.Turn) -> bool:
    """Headlines or a memory discussed since the subject have a better claim on "tell me more"."""
    for stash in (news.last_items, memory.last_topic):
        other = stash.get(t.conversation_id)
        if isinstance(other, dict) and other["expires"] - _NEWER_BY_S > last_topic["at"]:
            return True
    return False


def knowledge_followup(t: turn.Turn, route: str) -> bool:
    """Ground a follow-up about the subject just described ("was she married?", "tell me more").

    Args:
        t: The turn.
        route: Where the turn was routed.

    Returns:
        True when this turn is one (the model answers from the article).
    """
    if turn.B.knowledge is None or route not in _FOLLOWUP_ROUTES:
        return False
    # is_memory_query takes any "did she / when did he": right after a
    # biography that is usually about the biography, unless it names someone
    # in the house or asks about pills, meals or today.
    if route == "memory_query" and (
        extract_query_person(t.transcript) or is_household_question(t.transcript)
    ):
        return False
    sweep_topics()
    people.named_subject(t)
    if not last_topic:
        return False
    topic = last_topic["topic"]
    if not is_knowledge_followup(t.transcript, topic.title, t.language):
        return False
    if _newer_followup_waiting(t):
        return False
    t.extra_context = t.grounding = turn.B.knowledge.followup_context(topic, t.transcript)
    t.max_tokens = settings.KNOWLEDGE_FOLLOWUP_MAX_TOKENS
    last_topic["at"] = time.time()  # the conversation is still on this subject
    if focus.get("topic"):
        focus.touch()
    log.info("Knowledge follow-up: %r about %r", t.transcript, topic.title)
    return True
