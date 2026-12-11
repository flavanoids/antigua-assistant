"""Where Antigua stands, with the facts behind it (user decision 2026-12-08).

The stances are the household's own and stay local: config/stances.yaml
(git-ignored; stances.example.yaml is the template). When someone asks her
view on one of its topics, this module adds that topic's stance and facts next
to the question, so the small model argues from dated, documented findings and
not from memory, and every voice says the same.

Each fact should be a documented finding with its date, not a running number
that goes stale without saying so; anything newer is for a live lookup, and
the hint says so.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import yaml

from .settings import BASE_DIR, local_or_example

log = logging.getLogger(__name__)

STANCES_FILE = BASE_DIR / "server" / "config" / "stances.yaml"

# topic -> (what asks about it, the facts, the stance in a line), and her view
# on AI ethics; both from stances.yaml (local), else its tracked example.
TOPICS: dict[str, tuple[re.Pattern, str, str]] = {}
AI_VIEW = ""


def load(path: str | Path | None = None) -> None:
    """Read the stances file into TOPICS and AI_VIEW; a missing or broken file
    leaves her with no topic stances rather than failing the server."""
    global AI_VIEW
    path = local_or_example(path or STANCES_FILE)
    try:
        data = yaml.safe_load(Path(path).read_text()) or {}
        topics = {name: (re.compile(t["match"], re.I), (t.get("facts") or "").strip(), t["stance"].strip())
                  for name, t in (data.get("topics") or {}).items()}
    except (OSError, yaml.YAMLError, KeyError, TypeError, re.error) as e:
        log.warning("stances not loaded from %s: %s", path, e)
        data, topics = {}, {}
    TOPICS.clear()
    TOPICS.update(topics)
    AI_VIEW = (data.get("ai_view") or "").strip()


load()

# Asking her view, not for the news: "is it", "what do you think", "should".
_OPINION_RE = re.compile(
    r"\b(?:what\s+do\s+you\s+think|your\s+(?:view|opinion|take|stance)|do\s+you\s+(?:think|believe|support|agree|like)"
    r"|how\s+do\s+you\s+feel|is\s+(?:it|this|that|what)|are\s+they|was\s+(?:it|that)|should|right\s+or\s+wrong"
    r"|good\s+or\s+bad|really\s+(?:a\s+)?genocide|whose\s+side|which\s+side|what\s+about|how\s+bad|so\s+bad"
    r"|qu[eé]\s+opinas|qu[eé]\s+piensas|crees\s+que|est[aá]\s+bien|es\s+(?:un\s+)?genocidio)\b", re.I)


# A judgment word asks her view too ("Is that a war crime?", "Are they
# right?"); a plain yes/no ("Did they win?") or the news asks for a lookup.
_JUDGE_RE = re.compile(r"\b(?:genocide|genocidio|war\s+crimes?|apartheid|ethnic\s+cleansing|wrong|evil|justified"
                       r"|fair|racist|fascist|terroris\w+|okay|ok|right)\b", re.I)
_NEWS_RE = re.compile(r"\b(?:latest|news|today|tonight|this\s+(?:week|morning)|happened|happening|how\s+many|death\s+toll"
                      r"|update|headlines?|noticias|hoy)\b", re.I)


def _asks_view(transcript: str) -> bool:
    if _NEWS_RE.search(transcript):
        return False
    return bool(_OPINION_RE.search(transcript) or _JUDGE_RE.search(transcript))


def topic(transcript: str) -> str | None:
    """The topic of an opinion question, or None (a news question is for a lookup)."""
    if not _asks_view(transcript):
        return None
    for name, (rx, _facts, _stance) in TOPICS.items():
        if rx.search(transcript):
            return name
    return None


def hint(name: str) -> str:
    """The direction for an opinion question on topic `name`."""
    _rx, facts, stance = TOPICS[name]
    out = f"They want your view. Where you stand: {stance}"
    if facts:
        out += (f" What you know, with dates (say each exactly as true as it is here — who concluded what, "
                f"and what is still undecided): {facts}")
    return out + (" Give your view plainly in two to four sentences, as yourself — never \"based on the "
                  "evidence\" or any mention of being given facts. Use only what's here: don't say how things "
                  "stand now, after these dates, and any number not given needs looking up — say so rather "
                  "than guess. No jokes.")
