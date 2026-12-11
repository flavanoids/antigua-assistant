"""Ingredient swaps ("can I use olive oil instead of butter?").

The curated table (recipe_subs) answers first; only a swap it doesn't list
goes to a web search, whose results ground the model's answer.
"""

from __future__ import annotations

import logging

from antigua_core import settings, turn
from antigua_core.intents.recipe import parse_swap_question
from antigua_core.intents.substitution import extract_substitution_ingredient
from antigua_core.recipe_subs import table_swap

log = logging.getLogger("antigua_core")


def handle(t: turn.Turn) -> turn.Response | None:
    """Answer from the swap table, or ground the model in search results.

    Args:
        t: The turn; on a search its grounding fields are filled in.

    Returns:
        The table's reply, or None to let the model answer (grounded when
        the search found anything).
    """
    pair = parse_swap_question(t.transcript)
    if pair:
        have, instead = pair
        said = table_swap(have, instead)
        if said:
            log.info("Substitution from the table: %r for %r", have, instead)
            return turn.speak(t, said)
    ingredient = extract_substitution_ingredient(t.transcript)
    try:
        _, results = turn.B.searxng.search(f"ingredient substitute for {ingredient}")
    except Exception:  # a failed search leaves the model to answer ungrounded
        log.warning("SearXNG substitution search failed", exc_info=True)
        return None
    if results:
        t.extra_context = turn.B.searxng.format_substitution_prompt(ingredient, results)
        t.grounding = t.extra_context
        t.max_tokens = settings.SEARCH_MAX_TOKENS
        log.info("Substitution: ingredient=%r results=%d", ingredient, len(results))
    else:
        log.info("Substitution: ingredient=%r returned no results", ingredient)
    return None
