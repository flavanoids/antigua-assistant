"""Claims about the real world right now, in a chat reply, and whether the
facts the turn had back them up (the grounded chat design notes).

The 4B model gives chat replies colour by inventing specifics: "vibing in the
heat" on a 55°F December day, "Morning!" at 1:45 PM, "the recipe on the
kitchen display", "the new market in zona 22". Prompt rules didn't stop it
(Phase 0 of the plan); this checks what she says against what's true.

Phase 0 uses find()/unsupported() to score the eval; Phase 2 drops the
unsupported sentences live. Opinions and hypotheticals ("I'd make mole") are
not claims: only weather, time of day, house state, household events and
local places are.

Regex work on one sentence: microseconds, no model calls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Claim:
    """One thing the sentence asserts about the world right now."""

    kind: str   # weather | daypart | house | event | place | perception
    text: str   # the words that made it a claim


@dataclass
class Facts:
    """What the turn knew to be true. None = unknown (nothing backs a claim)."""

    now: datetime = field(default_factory=datetime.now)
    temp_f: int | None = None
    sky: str = ""                    # "cloudy", "light rain", "sunny" …
    house: list[str] = field(default_factory=list)   # true house-state lines (Phase 1)


# ── Detectors ────────────────────────────────────────────────────────────────

# A weather word only counts with an anchor that makes it about the weather here
# and now ("the Phoenix heat", "it's hot out", "hoy va a salir sol"), so a hot
# sauce, a cold drink or "a sunny song" don't.
_WX_WORD = (r"heat|hot|humid(?:ity)?|muggy|sweltering|scorching|chilly|cold|freezing|warm"
            r"|rain(?:ing|y)?|drizzl\w*|sunny|sunshine|sun|sunrise|clouds?|cloudy|overcast|storm(?:y|s)?"
            r"|breeze|snow\w*|degrees"
            r"|calor|caluroso|bochorno|fr[ií]o|fresco|lluvi\w*|llueve|llover|sol|soleado|nublado|nubes"
            r"|tormenta|grados")
_WX_ANCHOR = (r"(?i:outside|out\s+there|out\s+today|today|tonight|this\s+(?:morning|afternoon|evening|week)"
              r"|right\s+now|in\s+here|weather|this\s+time\s+of\s+year|around\s+here|over\s+the\s+horizon"
              r")|in\s+[A-Z][a-z]+|[A-Z][a-z]+\s+(?i:heat|sun|weather|rain)"
              r"|en\s+[A-Z][a-záéíóú]+|(?i:afuera|hoy|ahorita|ahora|esta\s+(?:mañana|tarde|noche)|el\s+clima"
              r"|este\s+tiempo|por\s+aqu[ií])")
_WEATHER = re.compile(rf"(?:\b(?:{_WX_ANCHOR})\b[^.!?]{{0,40}}\b(?i:{_WX_WORD})\b"
                      rf"|\b(?i:{_WX_WORD})\b[^.!?]{{0,40}}\b(?:{_WX_ANCHOR})\b)")
# Said straight out, no anchor needed: "it's so hot", "está lloviendo", "hace calor".
_WX_DIRECT = re.compile(
    r"\b(?:it'?s|it\s+is)\s+(?:so\s+|really\s+|pretty\s+|kinda\s+|super\s+)?"
    r"(?:hot|cold|chilly|humid|muggy|raining|pouring|sunny|cloudy|freezing|warm|nice\s+out|breezy|windy|drizzling)\b"
    r"|\best[aá]\s+(?:lloviendo|nublado|soleado|haciendo\s+(?:calor|fr[ií]o))\b"
    r"|\bhace\s+(?:mucho\s+|un\s+)?(?:calor|fr[ií]o|sol|fresco|buen\s+tiempo)\b"
    # "the sun's doing its best", "the sun is out"
    r"|\bthe\s+sun(?:'s|\s+is)\s+(?:out|up|shining|doing|beating|peeking|coming)\b"
    r"|\bel\s+sol\s+(?:est[aá]|ya\s+sali[oó]|da\s+fuerte)\b"
    # "the Phoenix heat"; "this time of year … the heat" anywhere in the sentence
    r"|\b(?-i:[A-Z][a-z]+)\s+(?:heat|humidity|sun|weather|rain)\b"
    r"|\b(?:this\s+time\s+of\s+(?:the\s+)?year|(?:este\s+tiempo|esta\s+[ée]poca)\s+del\s+año)\b[^.!?]*?"
    r"\b(?:heat|hot|cold|humid\w*|calor|fr[ií]o)\b", re.I)
_DEGREES = re.compile(r"\b(\d{2,3})\s*(?:°|degrees|grados)", re.I)

_DAYPART = re.compile(
    r"\b(good\s+morning|morning(?=\s*!)|(?:mon|tues|wednes|thurs|fri|satur|sun)day\s+(?:morning|afternoon|evening|night)"
    r"|good\s+afternoon|good\s+evening|good\s+night|this\s+morning"
    r"|buenos\s+d[ií]as|buenas\s+tardes|buenas\s+noches|esta\s+mañana"
    r")\b", re.I)

_HOUSE = re.compile(
    r"\b(kitchen\s+display|the\s+display|on\s+the\s+screen|la\s+pantalla|playing\s+right\s+now|on\s+the\s+speakers?|the\s+tv\s+is"
    r"|est[aá]\s+sonando|the\s+lights?\s+(?:are|is)\s+(?:on|off)|las\s+luces\s+est[aá]n)\b", re.I)

_EVENT = re.compile(
    r"\b((?:while|as|when)\s+(?:you\s+two|you\s+both|you\s+guys|ustedes)\s+(?:are\s+)?"
    r"(?:get|cook|work|garden|clean|play|eat|dance|out|in\s+the|est[aá]n\s+\w+)\w*"
    r"|in\s+the\s+(?:garden|yard|backyard)|en\s+el\s+jard[ií]n"
    # what they did out there: "hope that walk didn't…", "after that long drive"
    r"|(?:that|your|the)\s+(?:long\s+)?(?:walk|run|drive|commute|flight|trip|workout|shift|meeting)\s+"
    r"(?:didn'?t|was|went|must|has|had|is)"
    r"|(?:after|from)\s+(?:that|your)\s+(?:long\s+)?(?:walk|run|drive|commute|flight|trip|workout|shift)"
    r"|just\s+(?:walked\s+in|came\s+(?:in|home|back)|got\s+(?:back|home)|popped\s+up)"
    r"|acaba(?:s|n)?\s+de\s+(?:llegar|entrar|salir|aparecer)"
    # what she did or noticed: "I just checked", "just spent the last hour", "acabo de escuchar"
    r"|i\s+(?:just\s+)?(?:checked\s+the|saw\s+(?:that|the|someone)|heard\s+(?:that|there|about|someone|the)"
    r"|noticed\s+(?:that|the|someone)|spent\s+the\s+last)|just\s+spent\s+the"
    r"|acabo\s+de\s+(?:escuchar|ver|o[ií]r|leer|notar|checar|revisar)"
    # how the house sounds or looks right now
    r"|the\s+(?:kitchen|house|living\s+room)\s+is\s+(?:finally\s+|so\s+|really\s+)?(?:quiet|loud|busy|empty|messy)"
    r"|la\s+(?:cocina|casa)\s+est[aá]\s+(?:muy\s+)?(?:tranquila|callada|llena|vac[ií]a))\b", re.I)

# She can't see anyone from a chat turn: "you look tired", "te ves cansado".
_PERCEPTION = re.compile(
    r"\b(you\s+sound\s+like\s+you|you\s+look\s+(?:like|tired|happy|sad|great|good|beat|exhausted|stressed|wiped|hungry)|you\s+seem\s+(?:tired|happy|sad|stressed)|i\s+can\s+see\s+(?:you|that\s+you)"
    r"|te\s+ves|se\s+te\s+ve|veo\s+que)\b", re.I)

_PLACE = re.compile(
    r"\b(zona\s+\d+|downtown|the\s+beach|la\s+playa|(?:that|the|ese|esa|el|la)\s+(?:new\s+|nuevo\s+|nueva\s+)?"
    r"(?:market|mercado|spot|restaurant|restaurante|taquer[ií]a|caf[eé]|park|parque)\s+(?:in|on|at|downtown|en|de\s+la)"
    r"|(?:that|ese|esa)\s+(?:new|nuevo|nueva)\s+\w+"
    r"|\w+\s+nuev[oa]\s+en\s+(?:la\s+zona|el\s+barrio|la\s+colonia)|new\s+\w+\s+(?:nearby|around\s+here|in\s+the\s+area))\b",
    re.I)


# Quoted words are a title, a saying or a line in a bit, not a claim; so is
# the rest of a comparison ("feel like you're already on the beach", "like a
# warm blanket, whatever's going on outside").
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|«[^»]*»|\*[^*]+\*"
                     r"|\b(?:feels?\s+like(?!\s+\d)|like\s+(?:you'?re|a|an)|as\s+if|como\s+si|como\s+un[ao]?)\b[^.!?]*", re.I)


def find(sentence: str) -> list[Claim]:
    """The claims about right now in one sentence (possibly none)."""
    sentence = _QUOTED.sub(" ", sentence)
    out: list[Claim] = []
    m = _WX_DIRECT.search(sentence) or _WEATHER.search(sentence)
    if m:
        out.append(Claim("weather", m.group(0)))
    else:
        # The older weather-only filter's words (grounding.py), so its factual
        # catches still count now that true weather may be spoken.
        d = _DEGREES.search(sentence) or _OLD_WX.search(sentence)
        if d:
            out.append(Claim("weather", d.group(0)))
    out += [Claim(kind, m.group(1)) for kind, rx in
            (("daypart", _DAYPART), ("house", _HOUSE), ("event", _EVENT), ("place", _PLACE),
             ("perception", _PERCEPTION))
            for m in [rx.search(sentence)] if m]
    return out


# ── Checks against the facts ─────────────────────────────────────────────────

_HEAT = re.compile(r"\b(heat|hot|humid\w*|muggy|sweltering|scorching|warm|calor\w*|bochorno)\b", re.I)
_COLD = re.compile(r"\b(chilly|cold|freezing|fr[ií]o|fresco)\b", re.I)
_SUN = re.compile(r"\b(sunny|sunshine|sun|sunrise|sol|soleado)\b", re.I)
_RAIN = re.compile(r"\b(rain\w*|drizzl\w*|storm\w*|lluvi\w*|llueve|llover|tormenta)\b", re.I)
_CLOUD = re.compile(r"\b(clouds?|cloudy|overcast|nublado|nubes)\b", re.I)


# "not that hot", "hace tan poco calor": saying it isn't hot is no heat claim.
_NOT_HEAT = re.compile(r"\b(?:not|isn'?t|no|poco|sin|nada\s+de)\s+(?:\w+\s+){0,2}?(?:hot|heat|warm|calor\w*)\b", re.I)


# The older filter's (grounding.py) factual words; its bare adjectives
# ("a sunny record") are left to the anchored _WEATHER/_WX_DIRECT.
_OLD_WX = re.compile(r"\bfeels\s+like\s+\d|\bforecast\b|\bhumidity\b|\bheat\s+index\b|\buv\s+index\b"
                     r"|\bchance\s+of\s+rain\b|\bthe\s+(?:heat|weather)\s+(?:is|was|has|today|out)\b"
                     r"|\b(?:highs?|lows?)\s+(?:of|around|near|in\s+the)\b", re.I)
# Nothing in the facts backs these: no humidity, wind or UV numbers.
_NO_DATA = re.compile(r"\b(?:humid\w*|muggy|uv\s+index|heat\s+index|breez\w*|windy|wind|humedad|viento)\b", re.I)
# Numbers about the weather must be ones the forecast line has (±3).
_WX_NUMBERS = re.compile(r"\b(?:highs?|lows?|forecast|feels?\s+like|around|near|degrees|grados|°|m[aá]xima|m[ií]nima)\b", re.I)
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90, "hundred": 100}


def _numbers(text: str) -> list[int]:
    nums = [int(n) for n in re.findall(r"\b(\d{1,3})\b", text)]
    return nums + [v for w, v in _TENS.items() if re.search(rf"\b{w}\b", text, re.I)]


def _weather_ok(sentence: str, f: Facts) -> bool:
    if f.temp_f is None and not f.sky:
        return False
    sentence = _NOT_HEAT.sub(" ", sentence)
    if _NO_DATA.search(sentence):
        return False
    sky = f.sky.lower()
    for d in _DEGREES.finditer(sentence):
        if f.temp_f is None or abs(int(d.group(1)) - f.temp_f) > 3:
            return False
    if _WX_NUMBERS.search(sentence):
        known = _numbers(" ".join(ln for ln in f.house if ln.startswith("Outside")))
        known += [f.temp_f] if f.temp_f is not None else []
        if any(all(abs(n - k) > 3 for k in known) for n in _numbers(sentence)):
            return False
    rules = ((_HEAT, f.temp_f is not None and f.temp_f >= 80),
             (_COLD, f.temp_f is not None and f.temp_f <= 60),
             (_SUN, any(w in sky for w in ("sun", "clear", "fair"))),
             (_RAIN, any(w in sky for w in ("rain", "shower", "storm", "drizzle"))),
             (_CLOUD, any(w in sky for w in ("cloud", "overcast"))))
    return all(ok for rx, ok in rules if rx.search(sentence))


def _part(hour: int) -> set[str]:
    parts = set()
    if 4 <= hour < 12:
        parts.add("morning")
    if 12 <= hour < 18:
        parts.add("afternoon")
    if 17 <= hour < 23:
        parts.add("evening")
    if hour >= 20 or hour < 4:
        parts.add("night")
    return parts


_PART_OF = (("morning", r"morning|mañana|d[ií]as|start|kick\s+off|empezar"),
            ("afternoon", r"afternoon|tardes"),
            ("evening", r"evening"),
            ("night", r"night|tonight|noche"))


def _daypart_ok(words: str, f: Facts) -> bool:
    day = re.match(r"(\w+day)\s", words, re.I)
    if day and day.group(1).lower() != f"{f.now:%A}".lower():
        return True   # "Saturday morning" on a Tuesday is a plan, not now
    now = _part(f.now.hour)
    for part, rx in _PART_OF:
        if re.search(rx, words, re.I):
            return part in now
    return True


# An offer or a question about the house isn't a claim about it ("¿Quieres ver
# algo en la pantalla?", "Want me to put music on?").
_OFFER = re.compile(r"\b(?:want\s+me\s+to|should\s+i|can\s+i|i\s+can|shall\s+i|quieres\s+que|puedo|te\s+pongo"
                    r"|se\s+te\s+antoja|want\s+to\s+(?:see|watch|hear))\b|\?\s*$", re.I)
_DISPLAY_WORDS = re.compile(r"display|screen|pantalla", re.I)
_NOT_PLAYING = re.compile(r"\b(?:no|nothing|not|nada|ninguna)\b[^.!?]{0,25}\b(?:music|playing|on|sonando|m[uú]sica)\b",
                          re.I)
_NOUNS = re.compile(r"\b(photo\s+clock|dashboard|camera|card|reloj|c[aá]mara)\b", re.I)


def _house_ok(sentence: str, f: Facts) -> bool:
    """A house claim that matches a fact line: the display shows what the line
    says, the music is what's playing (or nothing is)."""
    if _OFFER.search(sentence):
        return True
    lines = [ln.lower() for ln in f.house]
    low = sentence.lower()
    if _DISPLAY_WORDS.search(sentence):
        said = {m.group(1).lower() for m in _NOUNS.finditer(sentence)}
        shown = " ".join(ln for ln in lines if "display" in ln)
        return bool(said) and all(n in shown or (n == "reloj" and "clock" in shown) for n in said)
    music = " ".join(ln for ln in lines if "music" in ln or "playing now" in ln)
    if "no music is playing" in music:
        return bool(_NOT_PLAYING.search(low))
    words = {w for w in re.findall(r"[a-z]{4,}", music) if w not in {"playing", "music", "paused", "now"}}
    return bool(words) and len(words & set(re.findall(r"[a-z]{4,}", low))) >= 2


def unsupported(sentence: str, facts: Facts) -> list[Claim]:
    """The claims in the sentence nothing the turn knew backs up."""
    sentence = _QUOTED.sub(" ", sentence)
    bad = []
    for c in find(sentence):
        if c.kind == "weather":
            ok = _weather_ok(sentence, facts)
        elif c.kind == "daypart":
            ok = _daypart_ok(c.text, facts)
        elif c.kind == "house":
            ok = _house_ok(sentence, facts)
        else:   # events, local places, seeing them: nothing in a chat turn backs those
            ok = False
        if not ok:
            bad.append(c)
    return bad


# Asked again once when the first sentence claims what the turn didn't know.
# Names the kinds only, never the words, so the retry has nothing to copy.
RETRY_HINT = ("Answer again without describing the weather, the time of day, the house, places, "
              "or anything anyone did, looks like or sounds like: you don't know any of it. Keep "
              "to the question and your own opinions.")
