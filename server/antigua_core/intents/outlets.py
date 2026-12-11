"""Matter smart plugs (the Christmas lights), through Home Assistant.

Pure regex, no network; antigua_core/outlets.py does the HA calls. Curated
spoken names come first; plugs HA adds later are matched by their friendly
names once outlets.Outlets.learn() has seen them (the HA token's entity
allow-list still has to grant each new switch).

Routed ahead of Govee, whose "the lights" would otherwise take "turn on the
lights outside".
"""

import re
from typing import Any

FRIDGE = "switch.kitchen_fridge_christmas_lights"
KITCHEN_GARLAND = "switch.kitchen_christmas_garland"
STAIR_GARLAND = "switch.living_room_staircase_garland"
TREE = "switch.living_room_christmas_tree"
TREE_LIGHTS = "switch.smart_plug"   # the tree's built-in lights, its own plug
FRONT_YARD = ["switch.front_yard_front_yard_lights_switch_1",
              "switch.front_yard_front_yard_lights_switch_2"]
BACK_YARD = ["switch.back_yard_backyard_christmas_lights_switch_1",
             "switch.back_yard_backyard_christmas_lights_switch_2"]
ALL = [FRIDGE, KITCHEN_GARLAND, STAIR_GARLAND, TREE, TREE_LIGHTS, *FRONT_YARD, *BACK_YARD]

AMBIGUOUS = "the Christmas lights"   # spoken name that means "ask which"

_X = r"(?:christmas\s+|holiday\s+)?"     # optional "christmas" before the noun
_L = r"(?:\s+(?:christmas\s+)?lights?)?"  # optional trailing "lights"

# (pattern, entity ids, spoken name). Specific before general.
_TARGETS = [
    # The tree is two plugs (its own and its built-in lights); by default they
    # switch together (user decision 2026-11-30). Each is still reachable alone.
    (r"\bbuilt[\s-]*in\s+(?:(?:christmas|holiday)\s+)?(?:tree\s+)?lights?\b", [TREE_LIGHTS],
     "the tree's built-in lights"),
    (rf"\b{_X}tree\s+plug\b", [TREE], "the tree plug"),
    (rf"\b{_X}tree(?:\s+lights?)?\b|\blights?\s+on\s+the\s+tree\b", [TREE, TREE_LIGHTS], "the tree"),
    (rf"\bfridge{_L}\b|\blights?\s+on\s+the\s+fridge\b", [FRIDGE], "the fridge lights"),
    (rf"\bkitchen\s+{_X}garland\b", [KITCHEN_GARLAND], "the kitchen garland"),
    (rf"\b(?:staircase|stairs?|stairway|banister)\s+{_X}garland\b|\bgarland\s+on\s+the\s+stairs?\b",
     [STAIR_GARLAND], "the staircase garland"),
    (rf"\b{_X}garlands?\b", [KITCHEN_GARLAND, STAIR_GARLAND], "the garlands"),
    (rf"\bfront\s*yard{_L}\b|\bfront\s+{_X}lights\b", FRONT_YARD, "the front yard lights"),
    (rf"\bback\s*yard{_L}\b|\bback\s+{_X}lights\b", BACK_YARD, "the backyard lights"),
    (rf"\b(?:yard|outside|outdoor|exterior)\s+{_X}lights?\b|\b{_X}lights?\s+outside\b",
     FRONT_YARD + BACK_YARD, "the outside lights"),
    (r"\bkitchen\s+(?:christmas|holiday)(?:\s+(?:lights?|decorations?|stuff))?\b",
     [FRIDGE, KITCHEN_GARLAND], "the kitchen Christmas lights"),
    # The tree moved to the dining room (HA area, 2026-12-03); "dining room
    # tree" already reaches the tree pattern above.
    (r"\bdining\s+room\s+(?:christmas|holiday)(?:\s+(?:lights?|decorations?|stuff))?\b",
     [TREE, TREE_LIGHTS], "the dining room Christmas lights"),
    (r"\bliving\s+room\s+(?:christmas|holiday)(?:\s+(?:lights?|decorations?|stuff))?\b",
     [STAIR_GARLAND], "the living room Christmas lights"),
    # Everything needs "all"/"every": Whisper hears "the Christmas tree" as
    # "the Christmas lights" (2026-11-30), and that turned off the whole house.
    (r"\b(?:all|every)\s+(?:of\s+)?(?:the\s+)?(?:christmas|holiday)\s+(?:lights?|decorations?|stuff)\b"
     r"|\b(?:christmas|holiday)\s+decorations\b"
     r"|\b(?:all|every)\s+(?:of\s+)?(?:the\s+)?(?:smart\s+|christmas\s+|holiday\s+)?(?:plugs?|outlets?)\b"
     r"|\beverything\b",
     ALL, "all the Christmas lights"),
    # Bare "the Christmas lights": a status question covers them all; a
    # command asks which (AMBIGUOUS) instead of switching nine plugs.
    (r"\b(?:christmas|holiday)\s+lights?\b", ALL, AMBIGUOUS),
    # Bare "the outlets" / "the plugs" too: ask which, never all nine.
    (r"\b(?:the\s+)?(?:smart\s+|christmas\s+|holiday\s+)?(?:plugs|outlets)\b", ALL, AMBIGUOUS),
]
_TARGETS = [(re.compile(p, re.IGNORECASE), ids, spoken) for p, ids, spoken in _TARGETS]

# Plugs HA has that the curated list doesn't name: {entity_id: pattern, spoken}.
_learned: list = []


def learn(friendly_names: dict[str, str]) -> None:
    """Match every plug by its current HA friendly name, after the curated
    patterns: a plug added or renamed in HA is reachable by its new name with
    no code change. A 2-gang outlet's "Switch (1)"/"Switch (2)" share a name
    and switch together."""
    groups: dict[tuple, list] = {}
    for eid, name in sorted(friendly_names.items()):
        if not name:
            continue
        words = re.sub(r"\bswitch\s*\(?\d+\)?", "", name.lower())
        words = tuple(re.findall(r"[a-z0-9]+", words))
        if words:
            groups.setdefault(words, []).append(eid)
    out = []
    for words, ids in groups.items():
        pat = re.compile(r"\b" + r"\s+".join(map(re.escape, words)) + r"\b", re.IGNORECASE)
        spoken = next((_NAMES[e] for e in ids if e in _NAMES), "the " + " ".join(words))
        out.append((pat, ids, spoken))
    _learned[:] = out


_QUESTION_RE = re.compile(
    r"^\s*(?:are|is|was|were|which|what|did|do|does|have|has)\b", re.IGNORECASE)
_POWER_VERB_RE = re.compile(r"\b(?:turn|switch|shut|power|kill|flip|put|plug)\b", re.IGNORECASE)
_BARE_MAX_WORDS = 5

_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
        "forty five": 45, "forty-five": 45, "sixty": 60, "ninety": 90}
_DELAY_RE = re.compile(
    r"\b(?:in|after)\s+(?:(half\s+an?\s+hour)|(\d+|" + "|".join(sorted(_NUM, key=len, reverse=True))
    + r")\s+(minutes?|mins?|hours?|hrs?))\b",
    re.IGNORECASE)


def _delay_seconds(t: str) -> int | None:
    m = _DELAY_RE.search(t)
    if not m:
        return None
    if m.group(1):
        return 1800
    n = int(m.group(2)) if m.group(2).isdigit() else _NUM[m.group(2).lower()]
    return n * (3600 if m.group(3).lower().startswith("h") else 60)


def parse_outlet_request(transcript: str) -> tuple[str, list[str], str, Any] | None:
    """(action, entity_ids, spoken_name, param) or None.

    action "power": param = (on: bool, delay_s: int | None).
    action "status": param = None.
    action "which": bare "the Christmas lights" — ask, don't switch; param = on.
    """
    if not transcript:
        return None
    t = transcript.strip()
    for pat, ids, spoken in [*_TARGETS, *_learned]:
        m = pat.search(t)
        if not m:
            continue
        rest = (t[: m.start()] + " " + t[m.end():]).lower()
        if _QUESTION_RE.search(t):
            if re.search(r"\b(?:on|off|lit|plugged\s+in|running)\b", rest):
                return ("status", ids, spoken, None)
            return None
        if not (_POWER_VERB_RE.search(t) or len(t.split()) <= _BARE_MAX_WORDS):
            return None   # mentions the tree, isn't telling it to do anything
        on = (False if re.search(r"\boff\b", rest)
              else True if re.search(r"\bon\b", rest) else None)
        if on is None:
            return None
        if spoken is AMBIGUOUS:
            return ("which", ids, spoken, on)
        return ("power", ids, spoken, (on, _delay_seconds(t)))
    return None


_NAMES = {FRIDGE: "the fridge lights", KITCHEN_GARLAND: "the kitchen garland",
          STAIR_GARLAND: "the staircase garland", TREE: "the tree",
          TREE_LIGHTS: "the tree",
          **{e: "the front yard lights" for e in FRONT_YARD},
          **{e: "the backyard lights" for e in BACK_YARD}}


def name_of(entity_id: str) -> str:
    """Spoken name for one plug (a 2-gang pair shares one)."""
    if entity_id in _NAMES:
        return _NAMES[entity_id]
    for _pat, ids, spoken in _learned:
        if entity_id in ids:
            return spoken
    return entity_id.split(".", 1)[-1].replace("_", " ")
