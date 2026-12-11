"""Who holds a role, and who was just talked about.

"Who is the president of France", "show me the president of Guatemala in
1993", "who are the members of One Direction", "Obama's wife", "who wrote
Dune", "the first CEO of Apple": answered from Wikidata, never from what
the model remembers. Nothing here is a list of examples: the role is
matched against the names and aliases Wikidata gives its own properties
("wife" -> spouse, "architect" -> architect, "coach" -> head coach), so
any relation Wikidata records works. A few common roles skip that lookup.

Time: "in 1993", "first", "previous" and "current" use the start and end
dates on each statement. Countries and cities keep only their current
leader, so the full history comes from the office ("president of
Guatemala") and who held it (a SPARQL query on P39).

Who was mentioned: everyone a lookup found or an answer named, newest
first, for a while — "show me Harry" after the One Direction members,
"show me him" after any answer that named someone.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .knowledge import WikiKnowledge

log = logging.getLogger("antigua_core")

_WD = "https://www.wikidata.org/w/api.php"
_SPARQL = "https://query.wikidata.org/sparql"

# -- asking ----------------------------------------------------------------------

_SHOW = (r"(?:(?:can|could)\s+you\s+)?(?:please\s+)?(?:show|put\s+up|pull\s+up|bring\s+up|let\s+me\s+see)"
         r"(?:\s+(?:me|us))?\s+")
_SCREEN = r"(?:\s+(?:on|up\s+on)\s+the\s+(?:screen|display|tv))?"
_ORD = r"(?P<ord>first|1st|last|previous|former|current|present|new|latest|original)"
_YEAR = r"(?:\s+(?:in|during|back\s+in|around)\s+(?P<year>1\d{3}|20\d\d))?"
_THE_X_OF_Y = re.compile(
    r"^(?:the\s+)?(?:" + _ORD + r"\s+)?(?P<role>[a-z][\w.\-' ]{1,40}?)\s+(?:of|for|at|behind|in)\s+"
    r"(?:the\s+)?(?P<thing>.+?)" + _YEAR + r"$", re.IGNORECASE)
_POSSESSIVE = re.compile(
    r"^(?P<thing>.+?)['’]s?\s+(?:" + _ORD + r"\s+)?(?P<role>[a-z][\w.\- ]{1,30}?)" + _YEAR + r"$",
    re.IGNORECASE)
# "who wrote Dune", "who founded Anthropic", "who directed Jaws"
_VERBS = {
    "wrote": "author", "writes": "author", "directed": "director", "directs": "director",
    "founded": "founder", "co-founded": "founder", "started": "founder", "created": "creator",
    "painted": "creator", "sculpted": "creator", "drew": "creator", "invented": "inventor",
    "discovered": "discoverer", "designed": "architect", "built": "architect",
    "composed": "composer", "produced": "producer", "sang": "performer", "sings": "performer",
    "performed": "performer", "owns": "owner", "owned": "owner", "runs": "ceo", "ran": "ceo",
    "leads": "head", "led": "head", "coaches": "head coach", "coached": "head coach",
    "married": "spouse", "illustrated": "illustrator", "narrated": "narrator",
    "developed": "developer", "manages": "manager", "managed": "manager",
}
_WHO_VERB = re.compile(r"^who\s+(?P<verb>" + "|".join(map(re.escape, _VERBS)) + r")\s+(?:the\s+)?"
                       r"(?P<thing>.+?)" + _YEAR + r"$", re.IGNORECASE)
_WHO_IS = re.compile(r"^(?:and\s+|so\s+)?(?:who\s+(?:is|was|are|were)|who['’]s|who['’]re)\s+(?P<rest>.+)$",
                     re.IGNORECASE)
_SHOW_WHO = re.compile(r"^" + _SHOW + r"(?:who(?:\s+(?:is|was|are|were))?\s+)?(?P<rest>.+?)"
                       r"(?:\s+(?:is|was|are|were))?" + _SCREEN + r"$", re.IGNORECASE)
# Roles that aren't roles: "the weather in Paris", "the score of the game".
_NOT_ROLE = re.compile(
    r"(?i)^(?:weather|time|date|score|news|price|cost|population|capital|size|height|age|"
    r"name|meaning|history|story|plot|lyrics|words|rest|end|start|top|bottom|middle|"
    r"best|worst|most|least|number|address|phone|map|picture|pictures|photo|photos|"
    r"video|videos|song|songs|album|movie|show|book|recipe|way|distance|temperature)s?$")


@dataclass
class Ask:
    role: str
    thing: str
    year: int | None = None
    ordinal: str | None = None   # first | previous | current
    show: bool = False
    past: bool = False


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip(" ,.?!\"'")


def _ordinal(word: str | None) -> str | None:
    w = (word or "").lower()
    if w in ("first", "1st", "original"):
        return "first"
    if w in ("last", "previous", "former"):
        return "previous"
    if w in ("current", "present", "new", "latest"):
        return "current"
    return None


def parse(transcript: str) -> Ask | None:
    """A question about who holds a role, or None."""
    t = _clean(transcript or "")
    show = False
    m = _SHOW_WHO.match(t)
    if m:
        show, t = True, _clean(m.group("rest"))
    else:
        m = _WHO_IS.match(t)
        if m:
            t = _clean(m.group("rest"))
        elif not _WHO_VERB.match(t):
            return None
    past = bool(re.search(r"(?i)\b(?:was|were)\b", transcript or ""))
    m = _WHO_VERB.match(t if not show else "who " + t) or _WHO_VERB.match(t)
    if m:
        return Ask(_VERBS[m.group("verb").lower()], _clean(m.group("thing")),
                   int(m.group("year")) if m.group("year") else None, None, show, past)
    for rx in (_THE_X_OF_Y, _POSSESSIVE):
        m = rx.match(t)
        if not m:
            continue
        if rx is _THE_X_OF_Y and not re.match(r"(?i)^the\s", t) and not m.group("year"):
            continue  # "show me pictures of Paris" isn't a role
        role, thing = _clean(m.group("role")).lower(), _clean(m.group("thing"))
        if not thing or _NOT_ROLE.match(role) or len(role.split()) > 4 or len(thing.split()) > 8:
            return None
        return Ask(role, thing, int(m.group("year")) if m.group("year") else None,
                   _ordinal(m.group("ord")), show, past)
    return None


_SHOW_NAME = re.compile(r"^" + _SHOW + r"(?P<name>.+?)" + _SCREEN + r"$", re.IGNORECASE)
_NOT_A_NAME = re.compile(
    r"(?i)^(?:me|us|it|that|this|them|him|her|the\b|a\b|an\b|my\b|our\b|your\b|some\b|"
    r"pictures?|photos?|images?|what|how|where|when|why|which|more|less|again|everything|"
    r"something|anything)")


def parse_show_name(transcript: str) -> str | None:
    """"Show me Harry", "pull up Zayn Malik on the screen": the name, or None.
    Only capitalised words — STT writes names that way — and never "show me
    the weather" (those belong to their skills, which run first)."""
    m = _SHOW_NAME.match(_clean(transcript or ""))
    if not m:
        return None
    name = _clean(m.group("name"))
    words = name.split()
    if not words or len(words) > 5 or _NOT_A_NAME.match(name) or " who " in f" {name.lower()} ":
        return None
    if not all(w[:1].isupper() or w.lower() in _PARTICLES for w in words):
        return None
    return name


# -- remembering who was mentioned ---------------------------------------------

_PARTICLES = {"de", "del", "la", "le", "van", "von", "da", "di", "dos", "das", "bin", "al", "y", "e"}
_KEEP = 15 * 60
_lock = threading.Lock()
_mentioned: list = []   # [(at, name, qid)], newest last

# A word is capitalised; a period only ends an initial ("Tom B. Brown"),
# never a sentence ("…Niall Horan. They were…").
_WORD = r"[A-ZÀ-Ý](?:[\w’'-]+|\.)"
_NAME_RE = re.compile(
    r"\b(" + _WORD + r"(?:\s+(?:(?:de|del|la|le|van|von|da|di|dos|bin|al|y)\s+)?" + _WORD + r"){1,3})")
_NOT_PEOPLE = re.compile(
    r"(?i)^(?:the|a|an|this|that|these|those|he|she|they|it|in|on|at|as|and|but|so|his|her|their|"
    r"its|from|after|before|during|since|when|while|with|by|for|of|to|united|democratic|republican|"
    r"national|new|north|south|east|west|saint|st\.?|mount|lake|university|college|school)\b")


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def note(name: str, qid: str = "") -> None:
    if not name:
        return
    now = time.time()
    with _lock:
        _mentioned[:] = [m for m in _mentioned if now - m[0] < _KEEP and fold(m[1]) != fold(name)]
        _mentioned.append((now, name, qid))
        del _mentioned[:-60]


def names_in(text: str) -> list:
    """Name-shaped phrases in an answer, in order: candidates, not facts."""
    out = []
    for m in _NAME_RE.finditer(text or ""):
        n = m.group(1).strip(" .’'")
        n = re.sub(r"['’]s$", "", n)
        while n and _NOT_PEOPLE.match(n):
            n = n.split(" ", 1)[1] if " " in n else ""
        if n and len(n.split()) >= 2 and n not in out:
            out.append(n)
    return out


def note_reply(text: str) -> None:
    for n in names_in(text):
        note(n)


def recall(query: str = "") -> list:
    """Mentioned names matching `query` ("Harry" -> "Harry Styles"), newest
    first; every mention when `query` is empty. [(name, qid)]"""
    now = time.time()
    want = fold(query).split()
    with _lock:
        recent = [m for m in reversed(_mentioned) if now - m[0] < _KEEP]
    out = []
    for _, name, qid in recent:
        words = fold(name).replace("-", " ").split()
        if all(w in words for w in want):
            out.append((name, qid))
    return out


def forget() -> None:
    with _lock:
        _mentioned.clear()


# -- finding out ------------------------------------------------------------------

# Common roles -> properties, tried in order; the rest are found by name.
_FAST = {
    "president": ["P35", "P488", "P1037"], "head of state": ["P35"], "king": ["P35"],
    "queen": ["P35"], "monarch": ["P35"], "emperor": ["P35"], "empress": ["P35"],
    "ruler": ["P35"], "prime minister": ["P6"], "premier": ["P6"], "chancellor": ["P6"],
    "head of government": ["P6"], "mayor": ["P6"], "governor": ["P6"], "leader": ["P6", "P35", "P488"],
    "head": ["P6", "P35", "P488", "P1037"],
    "ceo": ["P169"], "c.e.o.": ["P169"], "chief executive": ["P169"], "chief executive officer": ["P169"],
    "boss": ["P169", "P1037"], "founder": ["P112"], "co-founder": ["P112"], "cofounder": ["P112"],
    "owner": ["P127"], "chair": ["P488"], "chairman": ["P488"], "chairwoman": ["P488"],
    "chairperson": ["P488"], "coach": ["P286"], "head coach": ["P286"], "manager": ["P286", "P1037"],
    "member": ["P527"], "members": ["P527"], "band members": ["P527"],
    "director": ["P57", "P1037"], "author": ["P50"], "writer": ["P50", "P58"],
    "spouse": ["P26"], "wife": ["P26"], "husband": ["P26"], "partner": ["P451", "P26"],
    "father": ["P22"], "dad": ["P22"], "mother": ["P25"], "mom": ["P25"],
    "children": ["P40"], "kids": ["P40"], "son": ["P40"], "daughter": ["P40"],
    "siblings": ["P3373"], "brother": ["P3373"], "sister": ["P3373"],
    "architect": ["P84"], "creator": ["P170"], "painter": ["P170"], "inventor": ["P61"],
    "discoverer": ["P61"], "composer": ["P86"], "producer": ["P162"], "performer": ["P175"],
    "designer": ["P287"], "captain": ["P634"],
    "pope": ["P35"], "illustrator": ["P110"], "narrator": ["P2438"], "developer": ["P178"],
}
# How a role reads on the card.
_ROLE_WORDS = {"ceo": "CEO", "c.e.o.": "CEO", "cofounder": "co-founder", "dad": "father",
               "mom": "mother", "kids": "children", "author": "author", "creator": "creator"}
_CACHE_NOW = 24 * 3600        # who holds it now
_CACHE_PAST = 30 * 24 * 3600  # who held it in 1993, or first
_CACHE_MISS = 3600            # nothing found: try again later


def _key(ask: Ask) -> str:
    return "|".join([ask.role, fold(ask.thing), str(ask.year or ""), ask.ordinal or ""])


# Heads of state/government: the office's whole history (country -> office).
_OFFICE_OF = {"P35": "P1906", "P6": "P1313"}


@dataclass
class Holder:
    qid: str
    name: str = ""
    start: str = ""   # +1993-06-06T00:00:00Z
    end: str = ""
    title: str = ""   # their Wikipedia article (en)
    again: list = field(default_factory=list)  # other terms, same person


@dataclass
class Answer:
    ask: Ask
    thing: str            # "Guatemala"
    thing_qid: str
    relation: str         # "head of state", "member of sports team"…
    people: list = field(default_factory=list)
    office: str = ""      # "president of Guatemala"
    group: bool = False   # the answer is its members: show the group
    thing_title: str = ""  # its Wikipedia article (en)

    def main(self) -> Holder | None:
        """The one to show: in office longest that year, the current one,
        else the first."""
        if not self.people:
            return None
        if self.ask.year and len(self.people) > 1:
            return max(self.people, key=lambda h: _overlap(h, self.ask.year))
        if self.ask.ordinal == "first" or not any(h.start for h in self.people):
            return self.people[0]
        return self.people[-1]

    def kicker(self) -> str:
        """The card's label: the role asked about ("Head coach of the Dallas
        Cowboys", "President of Guatemala, 1993"), not a guess from their
        occupations. A band's members keep the band's own card."""
        if self.group:
            return ""
        role = self.office or f"{_ROLE_WORDS.get(self.ask.role, self.ask.role)} of {self.thing}"
        role = role[:1].upper() + role[1:]
        if self.ask.year:
            role += f", {self.ask.year}"
        elif self.ask.ordinal == "first":
            role = "First " + role[:1].lower() + role[1:]
        return role

    def context(self) -> str:
        role = self.office or f"{self.ask.role} of {self.thing}"
        when = f" in {self.ask.year}" if self.ask.year else ""
        if self.ask.ordinal:
            when += f" ({self.ask.ordinal})"
        lines = [f"Wikidata, {role}{when}:"]
        for h in self.people:
            span = ", and ".join(x for x in [_span(h)] + [_span(a) for a in h.again] if x)
            lines.append(f"- {h.name}" + (f" ({span})" if span else ""))
        if self.ask.show:
            lines.append("Their card is going up on the kitchen display right now, so just say "
                         "who it is; never say you can't show them.")
        lines.append(
            "Answer the question in one or two short spoken sentences from these facts only. "
            "If several held it in that year, say who and when. Name dates as words a person "
            "would say, and don't mention Wikidata.")
        return "\n".join(lines)


def _year_of(t: str) -> int | None:
    m = re.match(r"^[+]?(-?\d{1,4})-", t or "")
    return int(m.group(1)) if m else None


def _overlap(h: Holder, year: int) -> float:
    s, e = _day(h.start, year, True), _day(h.end, year, False)
    return max(0.0, e - s)


def _day(t: str, year: int, start: bool) -> float:
    """Where in `year` (0..1) a date falls, clamped."""
    y = _year_of(t)
    if y is None:
        return 0.0 if start else 1.0
    if y < year:
        return 0.0
    if y > year:
        return 1.0
    m = re.match(r"^[+]?\d{1,4}-(\d\d)-(\d\d)", t)
    mo, d = (int(m.group(1)) or 1, int(m.group(2)) or 1) if m else (1, 1)
    return ((mo - 1) * 30.5 + d) / 366


def _pretty(t: str) -> str:
    m = re.match(r"^[+]?(\d{1,4})-(\d\d)-(\d\d)", t or "")
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    months = ["January", "February", "March", "April", "May", "June", "July", "August",
              "September", "October", "November", "December"]
    if mo == 0:
        return str(y)
    return f"{d} {months[mo - 1]} {y}" if d else f"{months[mo - 1]} {y}"


def _span(h: Holder) -> str:
    s, e = _pretty(h.start), _pretty(h.end)
    if s and e:
        return f"{s} to {e}"
    if s:
        return f"since {s}"
    if e:
        return f"until {e}"
    return ""


def _in_year(h: Holder, year: int) -> bool:
    s, e = _year_of(h.start), _year_of(h.end)
    return (s is None or s <= year) and (e is None or e >= year) and (s is not None or e is not None)


def _qual_time(c: dict, pid: str) -> str:
    for q in (c.get("qualifiers") or {}).get(pid, []):
        v = (q.get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("time"):
            return v["time"]
    return ""


def _holders(claims: list) -> list:
    out = []
    for c in claims:
        v = (c.get("mainsnak", {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id"):
            out.append((Holder(v["id"], start=_qual_time(c, "P580"), end=_qual_time(c, "P582")),
                        c.get("rank", "normal")))
    return out


def _pick(found: list, ask: Ask) -> list:
    """Holders for the time asked about, oldest first."""
    hs = [h for h, _ in found]
    if ask.year:
        hs = [h for h in hs if _in_year(h, ask.year)]
    elif ask.ordinal == "first":
        dated = sorted((h for h in hs if h.start), key=lambda h: _year_of(h.start) or 0)
        hs = dated[:1] or hs[:1]
    elif ask.ordinal == "previous":
        ended = sorted((h for h in hs if h.end), key=lambda h: (h.end, h.start))
        hs = ended[-1:]
    else:
        # The current one(s); none (a band that split, a late spouse) -> all.
        preferred = [h for h, r in found if r == "preferred"]
        dated = any(h.start or h.end for h in hs)
        current = preferred or ([h for h in hs if not h.end] if dated else [])
        hs = current or hs
    hs.sort(key=lambda h: (h.start or "", h.end or ""))
    return hs


class Roles:
    """Who holds a role, from Wikidata, with the answers cached."""

    def __init__(self, wk: WikiKnowledge) -> None:
        self.wk = wk
        self._props: dict = {}   # P-id -> {names}
        self._cache: dict | None = None  # roles_cache.json, loaded on first use
        self._cache_lock = threading.Lock()
        self._labels: dict = {}  # P-id -> its label

    def _get(self, **params) -> dict:
        return self.wk._get(_WD, {**params, "format": "json"})

    def _entities(self, ids: list, props: str = "claims|labels|sitelinks") -> dict:
        out: dict = {}
        for i in range(0, len(ids), 50):
            d = self._get(action="wbgetentities", ids="|".join(ids[i:i + 50]), props=props,
                          languages="en|mul", sitefilter="enwiki")
            out.update(d.get("entities") or {})
        return out

    @staticmethod
    def label(ent: dict) -> str:
        labels = ent.get("labels") or {}
        name = (labels.get("en") or labels.get("mul") or {}).get("value", "")
        return name or ((ent.get("sitelinks") or {}).get("enwiki") or {}).get("title", "")

    def _prop_names(self, pids: list) -> dict:
        want = [p for p in pids if p not in self._props]
        if want:
            for pid, ent in self._entities(want, "labels|aliases").items():
                self._labels[pid] = self.label(ent)
                names = {self.label(ent).lower()}
                names |= {a["value"].lower() for a in (ent.get("aliases") or {}).get("en", [])}
                self._props[pid] = {n for n in names if n}
        return {p: self._props.get(p, set()) for p in pids}

    def _pids_for(self, role: str, ent: dict) -> list:
        """Properties of `ent` that mean `role`: the common ones, then any
        whose name or alias is the role ("wife" is an alias of spouse)."""
        claims = ent.get("claims") or {}
        fast = [p for p in _FAST.get(role, []) if p in claims or _OFFICE_OF.get(p) in claims]
        if fast:
            return fast
        singular = re.sub(r"(?<!s)s$", "", role)
        item_pids = [p for p, cs in claims.items()
                     if cs and cs[0].get("mainsnak", {}).get("datatype") == "wikibase-item"]
        names = self._prop_names(item_pids)
        # Exact names only: "the best player in the NBA" must not land on
        # some property that merely contains "player".
        return [p for p, ns in names.items() if role in ns or singular in ns][:3]

    def _office_history(self, office: str) -> list:
        q = ("SELECT ?p ?s ?e WHERE { ?p p:P39 ?st. ?st ps:P39 wd:%s. "
             "OPTIONAL{?st pq:P580 ?s} OPTIONAL{?st pq:P582 ?e} }" % office)
        d = self.wk._get(_SPARQL, {"query": q, "format": "json"})
        out = []
        for b in (d.get("results") or {}).get("bindings", []):
            qid = b["p"]["value"].rsplit("/", 1)[-1]
            s = b.get("s", {}).get("value", "")
            e = b.get("e", {}).get("value", "")
            out.append((Holder(qid, start=("+" + s) if s else "", end=("+" + e) if e else ""), "normal"))
        return out

    def resolve(self, ask: Ask) -> Answer | None:
        """Kept answers first (`_CACHE_*`), then `_resolve`."""
        key = _key(ask)
        hit = self._cache_get(key)
        if hit is not None:
            log.info("Roles: %s of %s from the cache", ask.role, ask.thing)
            return replace(hit, ask=ask) if hit.people else None
        ans = self._resolve(ask)
        self._cache_put(key, ans, ask)
        return ans

    # -- keeping answers: who held an office in 1993 never changes; who
    # holds it now can, so a day; a miss is tried again within the hour.
    def _cache_path(self) -> Path:
        from . import settings
        return Path(settings.DATA_DIR) / "roles_cache.json"

    def _cache_load(self) -> dict:
        if self._cache is None:
            try:
                self._cache = json.loads(self._cache_path().read_text())
            except (OSError, ValueError):
                self._cache = {}
        return self._cache

    def _cache_get(self, key: str) -> Answer | None:
        with self._cache_lock:
            e = self._cache_load().get(key)
        if not e or e["until"] < time.time():
            return None
        try:
            a = e["answer"]
            people = [Holder(**{**h, "again": [Holder(**x) for x in h.get("again", [])]})
                      for h in a["people"]]
            return Answer(**{**a, "ask": Ask(**a["ask"]), "people": people})
        except (TypeError, KeyError):
            return None

    def _cache_put(self, key: str, ans: Answer | None, ask: Ask) -> None:
        now = time.time()
        if ans is None:
            keep, ans = _CACHE_MISS, Answer(ask, "", "", "", [])
        elif ask.year or ask.ordinal == "first":
            keep = _CACHE_PAST
        else:
            keep = _CACHE_NOW
        with self._cache_lock:
            data = self._cache_load()
            for k in [k for k, v in data.items() if v["until"] < now]:
                del data[k]
            data[key] = {"until": now + keep, "answer": asdict(ans)}
            if keep == _CACHE_MISS:
                return  # misses stay in memory
            try:
                p = self._cache_path()
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(".tmp")
                tmp.write_text(json.dumps({k: v for k, v in data.items() if v["answer"]["people"]}))
                tmp.replace(p)
            except OSError as e:
                log.info("Roles: couldn't keep answers: %s", e)

    def _resolve(self, ask: Ask) -> Answer | None:
        """Cheapest first: the article titled exactly what was said
        ("France", one request), then Wikipedia's popular pick ("Obama" is
        Barack), then Wikidata's own search. Each candidate must have the
        role ("Apple" the fruit has no CEO), so a wrong first guess costs a
        request, not a wrong answer."""
        tried: set = set()

        def attempt(ids: list) -> Answer | None:
            ids = [i for i in dict.fromkeys(ids) if i and i not in tried]
            if not ids:
                return None
            tried.update(ids)
            if len(ids) == 1 and ask.role in _FAST:
                return self._fast(ask, ids[0])
            ents = self._entities(ids, "claims|labels|sitelinks")
            for qid in ids:
                ent = ents.get(qid) or {}
                for pid in self._pids_for(ask.role, ent):
                    ans = self._answer(ask, ent, pid)
                    if ans and ans.people:
                        return ans
            return None

        steps = (
            lambda: [self.wk.qid_of(ask.thing)],
            lambda: [getattr(self.wk.lookup(ask.thing), "qid", "")],
            lambda: [h["id"] for h in self._get(action="wbsearchentities", search=ask.thing,
                                                language="en", limit=6, type="item").get("search") or []],
        )
        for step in steps:
            try:
                ids = step()
            except Exception as e:
                log.info("Roles: a lookup for %r failed: %s", ask.thing, e)
                continue
            ans = attempt(ids)
            if ans:
                return ans
        return None

    def _claims(self, qid: str, pid: str) -> list:
        return (self._get(action="wbgetclaims", entity=qid, property=pid).get("claims") or {}).get(pid, [])

    def _fast(self, ask: Ask, qid: str) -> Answer | None:
        """A common role on one candidate: only the statements it needs —
        Microsoft's whole record is megabytes, its CEO a few hundred bytes."""
        head = None
        for pid in _FAST[ask.role]:
            claims = {pid: self._claims(qid, pid)}
            office = _OFFICE_OF.get(pid)
            if office and (ask.year or ask.ordinal in ("first", "previous") or not claims[pid]):
                claims[office] = self._claims(qid, office)
            if not any(claims.values()):
                continue
            if head is None:
                head = self._entities([qid], "labels|sitelinks").get(qid) or {}
            ans = self._answer(ask, {**head, "id": qid, "claims": claims}, pid)
            if ans and ans.people:
                return ans
        return None

    def _answer(self, ask: Ask, ent: dict, pid: str) -> Answer | None:
        claims = ent.get("claims") or {}
        found = _holders(claims.get(pid, []))
        office, office_label = "", ""
        office_pid = _OFFICE_OF.get(pid)
        if office_pid and claims.get(office_pid) and (ask.year or ask.ordinal in ("first", "previous")
                                                       or not found):
            v = (claims[office_pid][0].get("mainsnak", {}).get("datavalue") or {}).get("value") or {}
            office = v.get("id", "")
            if office:
                try:
                    hist = self._office_history(office)
                except Exception as e:
                    log.info("Roles: no office history for %s: %s", office, e)
                    hist = []
                if hist:
                    found = hist
        people = _pick(found, ask)
        if not people:
            return None
        names = self._entities(sorted({h.qid for h in people} | ({office} if office else set())),
                               "labels|sitelinks")
        for h in people:
            e = names.get(h.qid) or {}
            h.name = self.label(e)
            h.title = ((e.get("sitelinks") or {}).get("enwiki") or {}).get("title", "")
        if office:
            office_label = self.label(names.get(office) or {})
        merged: dict = {}
        for h in people:
            if not h.name:
                continue
            if h.qid in merged:  # married twice, in office twice
                merged[h.qid].again.append(h)
            else:
                merged[h.qid] = h
        people = list(merged.values())
        self._prop_names([pid])
        rel = self._labels.get(pid, pid)
        people = [h for h in people if h.qid != ent.get("id")]
        return Answer(ask, self.label(ent), ent.get("id", ""), rel, people, office_label,
                      group=pid == "P527",
                      thing_title=((ent.get("sitelinks") or {}).get("enwiki") or {}).get("title", ""))
