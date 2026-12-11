"""Follow-ups that only point at the thing just talked about: "what time do
they close", "what's their number", "how far is it", "is the other one
open". They mean something only while focus.py holds a place; the store
hours and directions parsers turn these down because "they" isn't a place.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime

from .live import _DAY, _day

# Words that point back at the place. "the other one" / "the second one"
# mean the runner-up of a "which is closest" answer.
_ALT = r"the\s+(?:other|second|next|farther|further)\s+(?:one|store|location|place)"
_MAIN = (r"(?:they|it|that|there|them|this|the\s+(?:first|closest|nearest|closer)\s+(?:one|store|location|place)|"
         r"(?:that|this|the)\s+(?:one|store|place|location|shop|restaurant))")
_REF = rf"(?P<ref>{_ALT}|{_MAIN})"
_POSS = r"(?:their|its|it's|the|that\s+(?:store|place)'?s)"

_LEAD = re.compile(r"^(?:(?:and|so|ok(?:ay)?|alright|um+|uh+|hey|antigua|well|also)[,\s]+)+", re.I)
_ASK = re.compile(r"^(?:do\s+you\s+know\s+|can\s+you\s+tell\s+me\s+|could\s+you\s+tell\s+me\s+)", re.I)

_RULES = [
    ("close", rf"^(?:what\s+time|when)\s+(?:do|does|will)\s+{_REF}\s+close{_DAY}$"),
    ("close", rf"^how\s+late\s+(?:are|is|do|does)\s+{_REF}\s+(?:open|stay\s+open){_DAY}$"),
    ("close", rf"^how\s+late\s+(?P<ref>they're|they\s+are|it's|it\s+is)\s+open{_DAY}$"),
    ("open", rf"^(?:what\s+time|when)\s+(?:do|does|will)\s+{_REF}\s+open(?:\s+up)?{_DAY}$"),
    ("open_now", rf"^(?:are|is)\s+{_REF}\s+(?:still\s+)?(?:open|closed)(?:\s+(?:right\s+)?now)?{_DAY}$"),
    ("hours", rf"^(?:what\s+are\s+)?{_POSS}\s+(?:store\s+)?hours{_DAY}$"),
    ("hours", rf"^what\s+are\s+the\s+hours\s+(?:for|at)\s+{_REF}{_DAY}$"),
    ("phone", rf"^(?:what(?:'s|\s+is)|give\s+me|do\s+you\s+have)\s+{_POSS}\s+(?:phone\s+)?number(?:\s+there)?$"),
    ("phone", r"^what(?:'s|\s+is)\s+the\s+(?:phone\s+)?number\s+(?:for|at)\s+(?P<ref>them|it|that\s+(?:one|store|place))$"),
    ("address", rf"^(?:what(?:'s|\s+is)|give\s+me)\s+{_POSS}\s+address(?:\s+there)?$"),
    ("address", rf"^where\s+(?:is|are)\s+{_REF}\s+exactly$"),
    ("address", r"^what\s+street\s+(?:is|are)\s+(?P<ref>it|they|that)\s+on$"),
    ("website", rf"^what(?:'s|\s+is)\s+{_POSS}\s+(?:web\s?site|web\s+page)$"),
    ("eta", rf"^how\s+far\s+(?:away\s+)?(?:is|are)\s+{_REF}(?:\s+from\s+(?:here|home|us))?$"),
    ("eta", rf"^how\s+long\s+(?:would|will|does)\s+it\s+take\s+(?:me\s+|us\s+)?to\s+(?:get|drive)\s+(?:to\s+)?{_REF}$"),
    ("eta", rf"^how\s+long\s+(?:of\s+a\s+drive\s+is\s+it\s+)?to\s+(?:get|drive)\s+(?:to\s+)?{_REF}$"),
    ("eta", rf"^how\s+long\s+to\s+{_REF}$"),
]
_RULES.append(("eta", rf"^(?:(?:get\s+me\s+)?directions|navigate|take\s+me)\s+to\s+{_REF}$"))

# While a map is up, a pin's letter is a place too: "how long to B", "when
# does C close". STT spells some letters out ("bee", "see").
_LETTER = r"(?:(?:pin|place|store|letter|number)\s+)?(?P<letter>[a-h]|bee|see|sea|dee)"
_LETTER_RULES = [(k, re.compile(rx.replace("(?P<ref>", rf"(?P<ref>{_LETTER}|", 1), re.I))
                 for k, rx in _RULES if "(?P<ref>" in rx]
_RULES = [(k, re.compile(rx, re.I)) for k, rx in _RULES]
_SPELLED = {"bee": "B", "see": "C", "sea": "C", "dee": "D"}


@dataclass
class PlaceFollowUp:
    kind: str            # close | open | open_now | hours | phone | address | website | eta
    alt: bool = False    # "the other one": the runner-up place
    day: date | None = None
    letter: str | None = None   # "how long to B": a pin on the map


def parse_place_followup(text: str, today: date | None = None, letters: bool = False) -> PlaceFollowUp | None:
    """`letters`: a map with lettered pins is up, so "B" names a place."""
    t = _ASK.sub("", _LEAD.sub("", (text or "").strip().rstrip(".?!").strip()))
    t = re.sub(r"\s+", " ", t.replace("’", "'"))
    for kind, rx in (_LETTER_RULES if letters else []) + _RULES:
        m = rx.match(t)
        if not m:
            continue
        gd = m.groupdict()
        ref = (gd.get("ref") or "").lower()
        alt = bool(re.match(_ALT, ref, re.I))
        letter = gd.get("letter")
        if letter:
            letter = _SPELLED.get(letter.lower(), letter.upper())
        return PlaceFollowUp(kind, alt, _day(gd.get("day"), today or datetime.now().date()), letter)
    return None


# ── "show it on the map" ──

_ON_MAP = r"(?:on|in)\s+(?:a|the)\s+map"
_IT = r"(?:it|that|them|those|this|these|they|that\s+(?:place|store|one)|the\s+other\s+one|where\s+(?:it|they)\s+(?:is|are))"
_SHOW = r"(?:(?:can|could)\s+you\s+)?(?:please\s+)?(?:show|put|pull\s+up|bring\s+up|display)(?:\s+(?:me|us))?"
_MAP_RULES = [
    # "show it on the map", "put those on a map", "show me on the map"
    ("focus", False, rf"^{_SHOW}(?:\s+{_IT})?\s+{_ON_MAP}$"),
    ("focus", False, r"^(?:map\s+(?:it|that|them)|show\s+(?:me\s+)?(?:a|the)\s+map)$"),
    ("focus", False, rf"^where\s+(?:is|are)\s+(?:it|they|that)\s+{_ON_MAP}$"),
    ("focus", True, r"^(?:show|put\s+up)(?:\s+me)?\s+the\s+(?:route|way|drive)(?:\s+there)?(?:\s+on\s+(?:a|the)\s+map)?$"),
    # "show me the closest Lowe's on the map", "show me H-E-B on a map"
    ("named", False, rf"^{_SHOW}\s+(?:the\s+)?(?P<place>[\w'&.\- ]+?)\s+{_ON_MAP}$"),
    ("named", False, rf"^where\s+(?:is|are)\s+(?:the\s+)?(?P<place>[\w'&.\- ]+?)\s+{_ON_MAP}$"),
    ("named", False, r"^(?:show\s+(?:me\s+)?)?(?:a\s+)?map\s+of\s+(?:the\s+)?(?P<place>[\w'&.\- ]+)$"),
    ("named", True, r"^(?:show|put\s+up)(?:\s+me)?\s+the\s+(?:route|way|drive)\s+to\s+(?:the\s+)?(?P<place>[\w'&.\- ]+?)(?:\s+on\s+(?:a|the)\s+map)?$"),
]
_MAP_RULES = [(k, r, re.compile(rx, re.I)) for k, r, rx in _MAP_RULES]


@dataclass
class MapRequest:
    place: str | None    # None: what's in focus
    route: bool = False  # "show me the route": the drive, not just the pin


def parse_map_request(text: str) -> MapRequest | None:
    t = _LEAD.sub("", (text or "").strip().rstrip(".?!").strip())
    t = re.sub(r"\s+", " ", t.replace("’", "'"))
    for kind, route, rx in _MAP_RULES:
        m = rx.match(t)
        if not m:
            continue
        if kind == "focus":
            return MapRequest(None, route)
        place = re.sub(r"^(?:closest|nearest)\s+", "", m.group("place").strip(), flags=re.I)
        if re.fullmatch(_IT, place, re.I) or place.lower() in ("route", "way"):
            return MapRequest(None, route)
        return MapRequest(place, route)
    return None


# A turn that leans on an earlier one ("they", "that", "the other one"):
# logged as a follow-up miss when nothing claims it (Phase 0 of the plan).
LEANS_BACK = re.compile(r"\b(?:they|them|their|it|its|that|there|those|the\s+(?:other|first|second)\s+one)\b", re.I)


# ── "graph that" ──

_GRAPH = r"(?:graph|chart|plot)"
_THAT = r"(?:that|it|this|those|these|them)"
_WHERE = r"(?:\s+(?:for\s+me|on\s+(?:the\s+)?(?:display|screen|tv)))*"
_PLEASE = r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
_CHART_FOCUS = [
    rf"^{_PLEASE}(?:make\s+(?:me\s+)?a\s+)?{_GRAPH}\s+(?:of\s+)?{_THAT}{_WHERE}$",
    rf"^{_PLEASE}(?:show|put|pull\s+up)(?:\s+(?:me|us))?\s+(?:a|the)\s+{_GRAPH}(?:\s+of\s+{_THAT})?{_WHERE}$",
    rf"^{_PLEASE}(?:show|put)(?:\s+(?:me|us))?\s+{_THAT}\s+(?:as|on|in)\s+a\s+{_GRAPH}{_WHERE}$",
]
_CHART_NAMED = [
    rf"^{_PLEASE}{_GRAPH}\s+(?P<what>.+?){_WHERE}$",
    rf"^{_PLEASE}(?:show|give|make|put\s+up|pull\s+up)(?:\s+(?:me|us))?\s+(?:a|the)\s+{_GRAPH}\s+(?:of|for)\s+(?P<what>.+?){_WHERE}$",
]
_CHART_FOCUS = [re.compile(rx, re.I) for rx in _CHART_FOCUS]
_CHART_NAMED = [re.compile(rx, re.I) for rx in _CHART_NAMED]


@dataclass
class ChartRequest:
    what: str | None    # None: the series in focus ("graph that")


def parse_chart_request(text: str) -> ChartRequest | None:
    t = _LEAD.sub("", (text or "").strip().rstrip(".?!").strip())
    t = re.sub(r"\s+", " ", t.replace("’", "'"))
    if any(rx.match(t) for rx in _CHART_FOCUS):
        return ChartRequest(None)
    for rx in _CHART_NAMED:
        m = rx.match(t)
        if m:
            what = m.group("what").strip()
            return ChartRequest(None if re.fullmatch(_THAT, what, re.I) else what)
    return None
