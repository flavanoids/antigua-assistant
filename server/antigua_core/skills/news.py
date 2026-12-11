"""Headlines from the household's news feeds; the model reads them out.

With no headlines to report, it says so itself: given an empty list, the
model once made up a plausible headline and credited it to the source.
"""

from __future__ import annotations

import logging
import time

from antigua_core import focus, settings, turn
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents.news import extract_news_category, extract_news_source, extract_news_topic

log = logging.getLogger("antigua_core")

# The headlines just read, for "tell me more about the second one": conv -> {items, expires}.
last_items = ExpiringMap("last_news_items")
_ITEMS_TTL_S = 300
_NO_SPORTS = (
    "I don't have general sports headlines, "
    "but ask me about a specific team or F1 for scores and results."
)


def _none_found(topic: str | None, category: str | None) -> str:
    if topic:
        return f"No headlines found about '{topic}' from your news sources."
    if category:
        return f"No {category} headlines currently available."
    return "No headlines currently available."


def handle(t: turn.Turn) -> turn.Response | None:
    """Ground the turn in the top headlines (by source, topic or category).

    Sports headlines aren't in the feeds: scores live in the sports skill,
    which takes a named team or F1 first.

    Args:
        t: The turn.

    Returns:
        A reply when there is nothing to read, else None for the model to
        read the headlines it was given.
    """
    source = extract_news_source(t.transcript)
    topic = extract_news_topic(t.transcript)
    category = extract_news_category(t.transcript)
    if category == "sports":
        return turn.speak(t, _NO_SPORTS)
    items = turn.B.news_cache.top_items(source, topic, category)
    log.info("News request: source=%s topic=%s category=%s", source, topic, category)
    if not items:
        reply = _none_found(topic, category)
        log.info("News: %s", reply)
        return turn.speak(t, reply)
    last_items[t.conversation_id] = {"items": items, "expires": time.time() + _ITEMS_TTL_S}
    focus.set("news", items[0].get("title", ""), items, "news")
    t.extra_context = turn.B.news_cache.format_for_prompt(source, topic, category)
    t.max_tokens = settings.NEWS_MAX_TOKENS
    return None
