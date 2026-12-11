"""Small everyday requests answered in code: a stopwatch, spelling, coin
flips and dice, "repeat that", "what can you do", bare "mute", "volume to
5", and an honest "I can't do that" for actions no skill handles (the
model, left alone, says "Got it" and does nothing)."""

import re

from .. import capabilities

# ── stopwatch ──

_STOPWATCH = r"(?:the\s+|a\s+|my\s+)?stop\s?watch"
_STOPWATCH_RE = [
    ("start", re.compile(rf"^(?:please\s+)?(?:start|begin|run|set)\s+{_STOPWATCH}\b", re.I)),
    ("stop", re.compile(rf"^(?:please\s+)?(?:stop|end|pause|cancel)\s+{_STOPWATCH}\b", re.I)),
    ("reset", re.compile(rf"^(?:please\s+)?(?:reset|restart|clear)\s+{_STOPWATCH}\b", re.I)),
    ("status", re.compile(
        rf"\b(?:how\s+long\s+(?:has|is)\s+{_STOPWATCH}|{_STOPWATCH}\s+(?:time|status)|"
        rf"what(?:'s|\s+is|\s+does)\s+{_STOPWATCH}(?:\s+(?:at|say|show))?|"
        rf"check\s+{_STOPWATCH})\b", re.I)),
]


def parse_stopwatch(text: str) -> str | None:
    t = text.strip().rstrip(".?!")
    for action, rx in _STOPWATCH_RE:
        if rx.search(t):
            return action
    return None


# ── spelling ──

_SPELL_RE = re.compile(
    r"^(?:(?:can|could)\s+you\s+)?(?:please\s+)?(?:how\s+(?:do|would)\s+(?:you|i|we)\s+spell|"
    r"spell(?:\s+out)?|what(?:'s|\s+is)\s+the\s+spelling\s+of)\s+"
    r"(?:the\s+word\s+)?[\"']?([a-z][a-z'\-]*(?:\s+[a-z][a-z'\-]*){0,2})[\"']?"
    r"(?:\s+for\s+me)?(?:\s+please)?$", re.I)


def parse_spell(text: str) -> str | None:
    m = _SPELL_RE.match(text.strip().rstrip(".?!,"))
    return m.group(1).lower() if m else None


# ── coin, dice, a random number ──

_NUM_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_COIN_RE = re.compile(r"\b(?:flip|toss)\s+a\s+coin\b|\bheads\s+or\s+tails\b", re.I)
_DICE_RE = re.compile(
    r"\broll\s+(a|an|one|two|three|four|five|six|\d)?\s*(?:(\d{1,3})[\s-]sided\s+)?(?:die|dice)\b", re.I)
_PICK_RE = re.compile(
    r"\b(?:pick|choose|give\s+me|say)\s+a\s+(?:random\s+)?number\s+(?:between|from)\s+"
    r"(-?\d+)\s+(?:and|to)\s+(-?\d+)\b", re.I)


def parse_random(text: str):
    """("coin",) / ("dice", count, sides) / ("number", low, high), or None."""
    if _COIN_RE.search(text):
        return ("coin",)
    m = _DICE_RE.search(text)
    if m:
        n = m.group(1) or "a"
        count = int(n) if n.isdigit() else _NUM_WORDS[n.lower()]
        sides = int(m.group(2) or 6)
        if not 1 <= count <= 6 or not 2 <= sides <= 100:
            return None
        if not m.group(1) and re.search(r"\bdice\b", m.group(0), re.I):
            count = 2 if re.search(r"\bthe\s+dice\b|\bsome\s+dice\b", text, re.I) else 1
        return ("dice", count, sides)
    m = _PICK_RE.search(text)
    if m:
        lo, hi = sorted((int(m.group(1)), int(m.group(2))))
        return ("number", lo, hi)
    return None


# ── "repeat that", "what can you do" ──

_REPEAT_RE = re.compile(
    r"^(?:sorry,?\s+|what\??,?\s+)?(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
    r"(?:repeat\s+(?:that|it|yourself|what\s+you\s+said)|say\s+(?:that|it)\s+again|"
    r"what\s+did\s+you\s+(?:just\s+)?say|come\s+again|one\s+more\s+time)"
    r"(?:\s+please)?$", re.I)

_HELP_RE = re.compile(
    r"^(?:help|help\s+me|what\s+(?:else\s+)?(?:can|do)\s+you\s+do|what\s+can\s+i\s+(?:ask|say\s+to)\s+you|"
    r"what\s+are\s+you\s+able\s+to\s+do|what\s+are\s+your\s+(?:skills|features)|"
    r"what\s+(?:kind\s+of\s+)?things\s+can\s+you\s+do)(?:\s+for\s+me)?$", re.I)


# ── "can you ...?" about what she can do ──
# Strong frames are about ability whatever follows ("are you able to play
# music"); they're answered ahead of the skills. A plain "can you X" is
# usually a polite command, so it's only a question when no skill claimed
# it, and only for verbs of doing ("can you tell me who..." stays a question
# for the skills and the model).

_LEAD = r"^(?:(?:hey|ok(?:ay)?|so|um+|uh+|wait|and)[,\s]+)*"
_ABILITY_STRONG = [
    ("what", re.compile(_LEAD + r"(?:what\s+(?:else\s+)?can\s+you\s+do\s+(?:with|about|for)|"
                        r"what\s+do\s+you\s+know\s+about\s+(?:controlling|using)|"
                        r"how\s+do\s+i\s+(?:get|ask|tell)\s+you\s+to)\s+(?P<x>.+?)[?.!]*$", re.I)),
    ("have", re.compile(_LEAD + r"do\s+you\s+have\s+(?P<x>(?:a|an|my|our|any)\s+.+?)[?.!]*$", re.I)),
    ("yes_no", re.compile(_LEAD + r"(?:are\s+you\s+able\s+to|is\s+it\s+possible\s+(?:for\s+you\s+)?to|"
                          r"do\s+you\s+know\s+how\s+to|do\s+you\s+have\s+(?:a\s+way|the\s+ability)\s+to|"
                          r"(?:can|could|do)\s+you\s+(?:control|access|handle|support|work\s+with)|"
                          r"do\s+you\s+(?:do|have\s+access\s+to))\s+(?P<x>.+?)[?.!]*$", re.I)),
]
_ABILITY_WEAK = re.compile(
    _LEAD + r"(?:can|could)\s+you\s+(?:ever\s+|also\s+|even\s+)?(?P<x>(?:play|set|turn|change|adjust|open|close|"
    r"send|read|record|make|show|lock|unlock|check|see|run|start|dim|order|buy|track|call|text|"
    r"email|use|connect|do|give|put)\b.+?)[?.!]*$", re.I)
# Not "can you tell me / look up / find out ...": that's asking for the thing
# ("can you tell me the history of cilantro in cooking" is a history question,
# not "can you cook?"), so it goes to the skills, search and the model.


def parse_ability(text: str, weak: bool = False) -> tuple[str, str] | None:
    """(kind, what they asked about) for "are you able to ...", "what can you
    do with ...", "do you have a ...", or with weak=True a plain "can you ...".
    kind is "yes_no", "what" or "have" (see capabilities.answer)."""
    t = text.strip()
    for kind, rx in _ABILITY_STRONG:
        m = rx.match(t)
        if m:
            return kind, m.group("x")
    if weak:
        m = _ABILITY_WEAK.match(t)
        if m:
            return "yes_no", m.group("x")
    return None


def is_repeat_request(text: str) -> bool:
    return bool(_REPEAT_RE.match(text.strip().rstrip(".?!")))


def is_help_request(text: str) -> bool:
    return bool(_HELP_RE.match(text.strip().rstrip(".?!")))


# ── bare mute, volume to a level ──

_MUTE_RE = re.compile(r"^(?:please\s+)?(un)?mute(?:\s+(?:it|that|this|the\s+(?:sound|volume|audio)))?"
                      r"(?:\s+please)?$", re.I)
_LEVEL_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_VOLUME_SET_RE = re.compile(
    r"^(?:please\s+)?(?:(?:set|turn|put|change|bring|lower|raise|drop|make)\s+)?(?:the\s+)?"
    r"(?:tv\s+|tv's\s+)?(?:volume|sound)\s+(?:down\s+|up\s+)?(?:to|at)\s+"
    r"(\d{1,3}|zero|one|two|three|four|five|six|seven|eight|nine|ten)\s*(percent|%)?$"
    r"|^volume\s+(\d{1,3}|zero|one|two|three|four|five|six|seven|eight|nine|ten)$", re.I)


def parse_mute(text: str) -> str | None:
    m = _MUTE_RE.match(text.strip().rstrip(".?!"))
    if not m:
        return None
    return "unmute" if m.group(1) else "mute"


def parse_volume_level(text: str) -> int | None:
    """0-100. "volume to 3" is on a 1-10 scale (30%), "to 30 percent" isn't."""
    m = _VOLUME_SET_RE.match(text.strip().rstrip(".?!"))
    if not m:
        return None
    raw = m.group(1) or m.group(3)
    n = int(raw) if raw.isdigit() else _LEVEL_WORDS[raw.lower()]
    if m.group(2) is None and n <= 10:
        n *= 10
    return n if 0 <= n <= 100 else None


# ── things she can't do ──
# Matched only when no skill claimed the request. A request that names one
# of these gets a specific answer; any other unclaimed command gets the
# general one. Questions and chat aren't commands, so they still reach the
# model.

# The patterns and replies live in capabilities.LIMITS, next to the skills
# they belong to.

_COMMAND_RE = re.compile(
    r"^(?:(?:hey|ok(?:ay)?|so|um+|uh+|please|now)[,\s]+)*(?:can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+)?"
    r"(?:please\s+)?(?:start|stop|set|turn|switch|open|close|send|"
    r"email|order|buy|book|schedule|cancel|delete|enable|disable|activate|record|dim|brighten|"
    r"lower|raise|adjust|unlock|arm|disarm|run|launch|connect|pair|track)\b", re.I)

# Ways of asking that the skills' own patterns don't expect. A near-miss is
# reworded with these and routed again (see reword()).
_REWORDS = [
    (re.compile(r"^(?:(?:hey|ok(?:ay)?|so|um+|uh+|please|now)[,\s]+)*"
                r"(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:go\s+ahead\s+and\s+)?", re.I), ""),
    (re.compile(r"^(?:start|begin|keep)\s+playing\b", re.I), "play"),
    (re.compile(r"[.!?]+$"), ""),
]


def reword(text: str) -> str | None:
    """The request in the plainest words a skill expects, or None if that
    changes nothing: "Start playing music." -> "play music"."""
    t = text.strip()
    for rx, rep in _REWORDS:
        t = rx.sub(rep, t).strip()
    return t if t and t.lower() != text.strip().rstrip(".!?").lower() else None


def unsupported_reply(text: str) -> str | None:
    """What to say for a command no skill can do, or None if it isn't one."""
    t = text.strip()
    for lim in capabilities.LIMITS:
        rx, reply = lim.pattern, lim.reply
        if rx.search(t) and (_COMMAND_RE.search(t) or rx.pattern.startswith("^")
                             or re.search(r"\b(?:what's|whats|what\s+is|where's|where\s+is|"
                                          r"do\s+i\s+have|read|check|any)\b", t, re.I)):
            return reply
    if _COMMAND_RE.search(t):
        cap = capabilities.near_miss(t)
        return capabilities.suggestion(cap, t) if cap else "I can't do that."
    return None
