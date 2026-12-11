"""One canonical spelling for the ways people ask the same question.

Intent parsers used to list the auxiliary forms they expected ("will it
take", "does it take"), so "how long is it going to take me to get to X" or
"how long's it gonna take" missed the skill and went to web search, which
can't answer them (the chat quality design notes, C). Parsers match
canonical_question(text) instead, and tests/test_paraphrases.py keeps the
variants honest.

Only grammar is rewritten (contractions, future forms), never content
words, so a destination or a name comes through as spoken.
"""

from __future__ import annotations

import re

# Applied in order; each is (pattern, replacement), case-insensitive.
_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p, re.I), r) for p, r in (
        (r"\bgonna\b", "going to"),
        (r"\bwanna\b", "want to"),
        (r"\bgotta\b", "got to"),
        # "how long's it" / "what's it gonna" → "is it"
        (r"\b(how\s+long|how\s+far|what|where|when)'s\s+it\b", r"\1 is it"),
        # Future with "going to" → "will": "is it going to take" → "will it take"
        (r"\b(?:is|'s)\s+(it|that|this)\s+going\s+to\b", r"will \1"),
        (r"\b(?:am)\s+i\s+going\s+to\b", "will i"),
        (r"\b(?:are)\s+(we|you|they)\s+going\s+to\b", r"will \1"),
        (r"\bi'?m\s+going\s+to\b", "i will"),
        (r"\b(we|you|they)'re\s+going\s+to\b", r"\1 will"),
        (r"\s{2,}", " "),
    ))


def canonical_question(text: str) -> str:
    """text with its auxiliaries folded to one form ("will it take")."""
    for rx, rep in _RULES:
        text = rx.sub(rep, text)
    return text.strip()
