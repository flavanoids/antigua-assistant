""""Repeat after me": she says back exactly what they say.

Without a skill the model promised to ("You say it, I'll say it") and then
answered the next line instead of repeating it: it has no way to hold an
intent across turns (the chat quality design notes, F). "Repeat after
me" alone opens a short window for the line; "repeat after me: <line>" does
it in one turn.
"""

from __future__ import annotations

import re

_REPEAT_RE = re.compile(
    r"^(?:(?:hey|ok(?:ay)?|so|alright)[,\s]+)*"
    r"(?:(?:can|could|will|would)\s+you\s+)?(?:please\s+)?(?:repeat|say)\s+after\s+me"
    r"(?:\s*[:,.\-–—]?\s+(?P<line>.+?))?\s*[.!?]*$",
    re.I,
)
_TRAILING_PLEASE_RE = re.compile(r"[,\s]+please$", re.I)


def parse_repeat(text: str) -> str | None:
    """The line to repeat ("" when it's still to come), or None if this
    isn't a repeat-after-me request."""
    m = _REPEAT_RE.match(text.strip())
    if not m:
        return None
    line = (m.group("line") or "").strip()
    if _TRAILING_PLEASE_RE.fullmatch(" " + line) or line.lower() in ("please", "ok", "okay"):
        line = ""
    return line
