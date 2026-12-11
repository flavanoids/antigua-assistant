"""Web search grounding: SearXNG results attached to the turn for the model to answer from."""

from __future__ import annotations

import logging
import re

from antigua_core import settings, turn, turn_timing
from antigua_core.intents.search import HOWTO_RE, build_search_query

log = logging.getLogger("antigua_core")

_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def run_search(t: turn.Turn, query: str, engines: str | None) -> None:
    """Search the web and attach what was found to the turn as grounding.

    Sets ``t.extra_context`` and ``t.grounding`` to the results, and gives
    "how do I..." answers room to finish. A failed or empty search leaves
    the turn as it was.

    Args:
        t: The turn.
        query: What to search for.
        engines: The SearXNG engines; the news engines mean a live search.
    """
    live = engines == settings.SEARCH_NEWS_ENGINES
    try:
        with turn_timing.timed("search"):
            direct_answer, results, query = turn.B.searxng.search_best(
                query,
                engines=engines,
                count=settings.SEARCH_LIVE_RESULT_COUNT if live else 0,
                wiki=not live,
                categories="news" if live else "general",
                fresh=bool(_YEAR_RE.search(query)),
            )
    except Exception:  # the model answers without it
        log.warning("SearXNG search failed", exc_info=True)
        return
    if not (direct_answer or results):
        log.info("Search: query=%r returned no results", query)
        return
    t.extra_context = turn.B.searxng.format_for_prompt(query, direct_answer, results, live=live)
    t.grounding = t.extra_context
    # "How do I install a Moen 1225 cartridge" can't be answered in 120
    # tokens without being cut off mid-step.
    long_answer = HOWTO_RE.search(t.transcript)
    t.max_tokens = settings.SEARCH_MAX_TOKENS_LONG if long_answer else settings.SEARCH_MAX_TOKENS
    log.info(
        "Search: query=%r answer=%s results=%d engines=%s",
        query,
        "yes" if direct_answer else "no",
        len(results),
        engines or settings.SEARCH_ENGINES,
    )


def handle(t: turn.Turn) -> None:
    """Ground a general question in a web search; the model answers.

    Args:
        t: The turn.

    Returns:
        Always None: the model answers from what was found.
    """
    query, engines = build_search_query(t.transcript)
    if query:
        run_search(t, query, engines)
