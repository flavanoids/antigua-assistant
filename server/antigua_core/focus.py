"""What the household is talking about, so a follow-up that only says "they"
or "it" reaches the right thing: "how long to Lowe's" then "what time do
they close". Plan: the follow up context design notes.

A skill that answers about a thing calls set(); the follow-up resolver in
pipeline.py reads get(). Household-wide rather than per conversation, like
the knowledge skill's subject: a follow-up asked a minute later with the
wake word is a new conversation id about the same thing.

Kinds: "place" (a commute.Place; `alts` holds the other places named in the
same answer, so "the other one" works), "topic" (a knowledge.Topic), "news"
(the headlines just read), "images" (a picture search's query), "memory"
(a household memory; never summarized), "series" (numbers a skill just gave:
a charts.Subject, for "graph that"; the house's own never summarized),
"show" (a shows.Show, for "is it renewed"), "movie" (a movies.Movie, for
"who's in it").
The skills keep their own follow-up state too; set() here makes the newest
subject win across skills and gives the search router a subject.
"""

import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import settings

if TYPE_CHECKING:
    from .charts import Subject


@dataclass
class Focus:
    kind: str
    label: str           # how a reply names it: "the Lowe's on Main Street"
    data: Any
    source: str          # the route that set it: "commute", "hours", ...
    at: float = field(default_factory=time.time)
    alts: list = field(default_factory=list)

    def age(self) -> float:
        return time.time() - self.at


_lock = threading.Lock()
_current: Focus | None = None


def _ttl(kind: str) -> float:
    return {"place": settings.FOCUS_PLACE_TTL, "topic": settings.KNOWLEDGE_TOPIC_TTL,
            "news": 300, "memory": 300, "images": 300,
            "series": 300, "show": 600, "movie": 600}.get(kind, settings.FOCUS_PLACE_TTL)


def set(kind: str, label: str, data: Any, source: str, alts=None) -> Focus:  # noqa: A001 — focus.set reads best
    global _current
    f = Focus(kind, label, data, source, alts=list(alts or []))
    with _lock:
        _current = f
    return f


def note_series(subject: "Subject", source: str) -> Focus:
    """Put numbers a skill just gave in focus, so "graph that" next charts them.

    Args:
        subject: The series (charts.Subject); its label names the focus.
        source: The skill that answered.

    Returns:
        The new focus.
    """
    return set("series", subject.label, subject, source)


def get(*kinds: str) -> Focus | None:
    """The live focus (of one of `kinds`, if given), or None once it's expired."""
    global _current
    with _lock:
        f = _current
        if f is not None and f.age() > _ttl(f.kind):
            _current = f = None
    if f is None or (kinds and f.kind not in kinds):
        return None
    return f


def touch() -> None:
    """The conversation is still on this subject: restart its clock."""
    with _lock:
        if _current is not None:
            _current.at = time.time()


def clear() -> None:
    global _current
    with _lock:
        _current = None


def summary(f: Focus | None = None) -> str:
    """A few words naming the subject for a web search ("" when it mustn't
    leave the house: a favorite, home, a household memory)."""
    f = f or get()
    if f is None:
        return ""
    if f.kind == "place":
        p = f.data
        if getattr(p, "private", False) or getattr(p, "kind", "poi") in ("home", "favorite"):
            return ""
        where = [x for x in (p.street, p.city or p.locality) if x]
        return ", ".join([p.name, *where])
    if f.kind in ("topic", "news", "images", "show", "movie"):
        return f.label
    if f.kind == "series" and getattr(f.data, "what", "") != "indoor":
        return f.label
    return ""
