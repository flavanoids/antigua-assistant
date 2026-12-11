"""Antigua's personality, decided per turn.

The system prompt says who she is; this decides how she plays a given moment.
Nothing here is a reply. It reads the turn (a joke request, a jab, small talk,
a question about her), sets how much edge it can take from the context (time
of night, whether she's being heckled, a configured sass level), and for jokes
picks a comic device and a subject she hasn't used lately. The result is a
one-line stage direction placed next to the question, like the Spanish hint,
and the model writes the words. Factual questions get no direction at all:
the prompt's "answer and stop" rule stands.
"""

import json
import random
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from . import household_memory, privacy, settings, sysinfo, voices, worldview

# ── Reading the turn ─────────────────────────────────────────────────────────

_JOKE_RE = re.compile(
    r"\b(?:tell|give|got|know|hear)\b.{0,20}\bjokes?\b|^(?:a\s+)?jokes?\b"
    r"|\b(?:say|tell me) something (?:funny|hilarious)\b|\bmake me (?:laugh|smile)\b"
    r"|\bcheer me up\b|\bmake me feel (?:good|better)\b|\b(?:are|r) you funny\b|\bbe funny\b|\bpun\b",
    re.I,
)
_JOKE_ABOUT_RE = re.compile(r"\b(?:jokes?|pun|something funny)\s+(?:about|on)\s+(.+?)[?.!]*$", re.I)
_DAD_RE = re.compile(r"\bdad jokes?\b|\bpuns?\b", re.I)
_ADULT_RE = re.compile(r"\b(?:dirty|adult|sex\w*|naughty|raunchy|spicy|kinky|r-rated|nsfw)\b", re.I)
_MORE_RE = re.compile(
    r"^(?:(?:ok(?:ay)?|alright|ha(?:ha)*|lol|nice|good one)[,.!\s]+)*"
    r"(?:another(?: (?:dad |good |funny )?(?:one|joke))?|one more|tell (?:me )?another(?: one| joke)?|again|more|do another)[.!?]*$",
    re.I,
)
_HECKLE_RE = re.compile(
    r"\b(?:not|wasn'?t|isn'?t|aren'?t) (?:very |that |even )?funny\b|\b(?:bad|terrible|lame|awful|corny) jokes?\b"
    r"|\bthat was (?:bad|terrible|lame|awful|corny)\b|\bi don'?t get it\b|\bboo+\b",
    re.I,
)
_ROAST_RE = re.compile(r"\broast (?:me|him|her|them|us|\w+)\b", re.I)
_JAB_RE = re.compile(
    r"\byou(?:'re| are| r)? (?:so |really |kind of |kinda |such an? )?"
    r"(?:dumb|stupid|useless|annoying|slow|lame|the worst|an idiot|broken|terrible|bad at|"
    r"full\s+of\s+shit|a\s+(?:piece\s+of\s+shit|bitch|jerk|dick|bastard)|an?\s+asshole)\b"
    r"|\byou suck\b|\bshut up\b|\bnobody asked\b|\bwhatever\b"
    r"|\b(?:fuck\s+you|fuck\s+off|bite\s+me|damn\s+you|go\s+to\s+hell|eat\s+shit)\b"
    r"|^(?:bullshit|asshole|bitch)[.!?]*$",
    re.I,
)
_PRAISE_RE = re.compile(
    r"\b(?:thanks?|thank you|good job|nice job|well done|you(?:'re| are) (?:the best|awesome|amazing|great|funny|hilarious|smart|so smart)"
    r"|i love you|love you|good girl|you rock)\b",
    re.I,
)
# A remark on the voice she borrows (2026-12-05): the wake gate lets one through
# (chat._WAKE_PROMPT) and the "voice" direction answers it with a joke. Only
# when the comparison is to a person: "you sound like a broken record" is no compliment.
_VOICE_RE = re.compile(
    r"\byou\s+(?:sound|talk|speak)\w*\s+(?:just\s+|exactly\s+|really\s+|a\s+lot\s+|so\s+)*like\s+"
    r"(?:him|her|them|us|me|my|our|your|dad|mom|mommy|daddy|father|mother|brother|sister|wife|husband"
    r"|son|daughter|grand(?:ma|pa|father|mother)|nana|papa|abuel[oa]|t[ií]o|t[ií]a)\b"
    r"|\b(?:is|was)\s+(?:that|this|it)\s+(?:really\s+|actually\s+|even\s+)?(?:your|her|his)\s+voice\b"
    r"|\byou\s+(?:have|got|'ve)\s+(?:his|her|their|my)\s+voice\b|\bwhose voice\s+(?:is|was)\b",
    re.I,
)
_ABOUT_HER_RE = re.compile(
    r"\b(?:how are you|how(?:'s| is) your (?:day|night|morning)|how(?:'ve| have) you been|what'?s up|sup"
    r"|who are you|what are you|tell me about yourself|are you (?:real|alive|human|a robot|happy|single|ok|okay|mad|smart|sassy|jealous|bored)"
    r"|do you (?:like|love|hate|ever|dream|sleep|get|think|have|want|know me)"
    r"|your favou?rite|what do you think (?:of|about) (?:me|us|yourself)|what'?s your (?:name|deal|problem)"
    r"|why are you|what makes you|are we friends"
    r"|are you (?:an? )?(?:ai|a\.i\.|artificial intelligence|llm|language model|chat ?bot|bot|computer|machine|program)"
    r"|how do you work|how were you made|what(?:'s| is) inside you)\b",
    re.I,
)
# The part of _ABOUT_HER_RE that's about being an AI. A sincere "are you real
# / an AI" gets no specs: given the model name on every one, the 4B recited
# "Qwen 3.5, a 4 billion parameter model" in nearly all of them (chat eval
# 2026-12-06). Only a question about how she works gets the model name.
_WHAT_ARE_YOU_RE = re.compile(
    r"\b(?:what are you|are you (?:real|alive|human|a robot|(?:an? )?(?:ai|a\.i\.|artificial intelligence"
    r"|llm|language model|chat ?bot|bot|computer|machine|program)))\b",
    re.I,
)
_HOW_YOU_WORK_RE = re.compile(
    r"\b(?:how do you work|how were you made|what(?:'s| is) inside you"
    r"|what (?:model|llm|ai) (?:are you|do you (?:run|use))|what do you run on|what are you running on)\b",
    re.I,
)
# A request to play along: a character, a voice, an impression. Without a
# direction the identity rules won and she stepped out of the bit to say she's
# an AI (chat eval 2026-12-06).
_PLAY_RE = re.compile(   # asked of her ("can you…", "let's…", or just the imperative), not "I pretend to…"
    r"^(?:(?:hey|ok(?:ay)?|so|alright|antigua|alexa)[,\s]+)*"
    r"(?:(?:can|could|would|will)\s+you\s+|let'?s\s+|please\s+|now\s+|i\s+want\s+you\s+to\s+)?"
    r"(?:role-?play(?:\s+as)?|pretend(?:\s+(?:to\s+be|you'?re|you\s+are|like))?|act\s+like|"
    r"(?:talk|speak)\s+like|say\s+(?:it|that|something)\s+(?:in\s+the\s+voice\s+of|like)|"
    r"do\s+(?:your|an?|me\s+an?)\s+(?:best\s+|quick\s+)?(?:[\w'-]+\s+){0,3}(?:impression|impersonation|voice|accent))\b",
    re.I,
)
# A hard time: no sass for this one. Both prompts joked at "I had a really
# rough day" (chat_eval 2026-12-08: "ready to judge your choices") because it
# took the chat direction and its sass level.
_ROUGH_RE = re.compile(
    r"\b(?:(?:rough|bad|hard|long|awful|terrible|horrible|crappy|shitty|tough|exhausting|stressful)\s+(?:day|week|night|morning|one)"
    r"|i'?m\s+(?:so\s+|really\s+|just\s+)?(?:stressed|sad|exhausted|burn(?:ed|t)\s+out|overwhelmed|down(?!\s+(?:to|for|with|here|there))|depressed|lonely|heartbroken|upset)"
    r"|i\s+feel\s+(?:so\s+|really\s+)?(?:awful|terrible|sad|down|crappy|like\s+crap|overwhelmed|lonely)"
    r"|d[ií]a\s+(?:bien\s+|muy\s+)?(?:pesado|feo|dif[ií]cil|horrible|terrible|malo)|mal\s+d[ií]a"
    r"|estoy\s+(?:bien\s+|muy\s+|tan\s+)?(?:triste|agotad[oa]|estresad[oa]|deprimid[oa]|desanimad[oa])"
    r"|me\s+siento\s+(?:bien\s+|muy\s+)?(?:mal|triste|sol[oa])"
    r")\b", re.I)

# Privacy, data and AI ethics about herself: answered only from privacy.py's
# facts, built from the settings that enforce them (2026-12-08).
_PRIVACY_RE = re.compile(
    r"\b(?:(?:are|is)\s+(?:you|she|antigua|it)\s+(?:always\s+)?(?:listening|recording|spying)"
    r"|always\s+listening|spy(?:ing)?\s+on|privacy|my\s+data|our\s+data|(?:what|which)\s+data"
    r"|what\s+do\s+you\s+(?:keep|save|store|record|remember\s+about\s+us|know\s+about\s+us)"
    r"|how\s+long\s+do\s+you\s+(?:keep|save|store)|do\s+you\s+(?:keep|save|store|record)\s+(?:what|everything|us|me|our|my)"
    r"|where\s+does\s+(?:it|my|our|that|this|everything|what\s+i\s+say)\s+\w*\s*go"
    r"|who\s+(?:else\s+)?(?:can|could)\s+(?:hear|see|listen|read)"
    r"|(?:send|sent|upload\w*)\s+(?:to\s+)?(?:the\s+)?(?:cloud|internet|company|google|amazon)"
    r"|ai\s+ethics|ethic\w*|deepfakes?|clon(?:e|ed|ing)\s+(?:my|her|his|our|your|their)?\s*voices?"
    r"|voice\s+clon\w*|(?:were|was|are)\s+you\s+trained|what\s+(?:were|was)\s+you\s+trained\s+on|how\s+(?:were|was)\s+you\s+trained|is\s+ai\s+(?:safe|wrong|okay|ok|creepy|ethical|evil|good|bad)"
    r"|how\s+(?:was|were|did)\s+(?:your|her)\s+voices?\s+(?:made|get\s+made|created|built)|where\s+(?:does|did)\s+your\s+voice\s+come\s+from"
    r"|(?:delete|erase|wipe)\s+(?:what\s+(?:i|we)\s+(?:said|say)|(?:my|our)\s+(?:data|recordings?|voices?|history|info\w*|transcripts?)|everything\s+you|the\s+recordings?)"
    r"|te\s+entrenaron|entrenad[oa]\s+con|clonar\s+(?:una\s+|la\s+|tu\s+|mi\s+)?voz|tus\s+voces|de\s+d[oó]nde\s+(?:sali[oó]|viene)\s+tu\s+voz|privacidad|me\s+(?:est[aá]s|est[aá]n)\s+(?:escuchando|grabando)|siempre\s+escuchas|mis\s+datos|nuestros\s+datos"
    r")\b", re.I)

_CHAT_RE = re.compile(
    r"^(?:(?:ugh|man|so|well|guess what|you know what)[,!\s]+)?"
    r"(?:i'?m (?:so |really |kind of |kinda )?(?:bored|tired|exhausted|hungry|stressed|sad|happy|cold|hot|sick|done)"
    r"|i (?:had|have had|hate|love|can'?t believe|just)\b|guess what|good (?:morning|night|evening|afternoon)"
    r"|(?:hey|hi|hello|yo)\b|i'?m (?:home|back|leaving|going to bed)|it'?s (?:monday|friday|so hot|so cold|been a))"
    r"|\b(?:what\s+the\s+fuck|what\s+the\s+hell|holy\s+shit|for\s+fuck'?s\s+sake|damn\s+it|dammit)\b"
    r"|\b(?:don'?t\s+you\s+think|isn'?t\s+it)\s+(?:(?:that|it)'?s\s+|this\s+is\s+)?(?:kind\s+of\s+|sort\s+of\s+)?(?:fucked\s+up|messed\s+up|crazy|nuts|bullshit)\b",
    re.I,
)

# Questions with a factual shape stay plain even if they mention "you".
_FACTUAL_RE = re.compile(
    r"^(?:what(?:'s| is| are| was| were) (?:the|a|an)\b|how (?:many|much|long|far|do i|do you (?:make|cook|spell|say|convert))"
    r"|when|where|which|who (?:is|was|were|won|wrote|invented)|convert|define|spell)\b",
    re.I,
)


def read_turn(transcript: str, last_kind: str | None = None) -> str | None:
    """The kind of moment this is, or None for a plain question/request."""
    s = transcript.strip()
    if not s:
        return None
    if last_kind in ("joke", "encore") and _MORE_RE.search(s):
        return "encore"
    if last_kind in ("joke", "encore", "roast") and _HECKLE_RE.search(s):
        return "heckle"
    if _ROAST_RE.search(s):
        return "roast"
    if _JOKE_RE.search(s):
        return "joke"
    if _JAB_RE.search(s):
        return "jab"
    if _PRAISE_RE.search(s):
        return "praise"
    if _VOICE_RE.search(s):
        return "voice"
    if _PLAY_RE.search(s):
        return "play"
    if _ROUGH_RE.search(s):
        return "rough"
    if _PRIVACY_RE.search(s) and not re.search(r"\btrain\s+(?:my|your|our|her)\s+voice\b", s, re.I):
        return "privacy"
    if worldview.topic(s):
        return "worldview"
    if _FACTUAL_RE.search(s):
        return None
    if _ABOUT_HER_RE.search(s):
        return "about_her"
    if _CHAT_RE.search(s):
        return "chat"
    return None


# ── Material: how a joke is built, and what it's about ───────────────────────

# Structures, not jokes. The model fills one in with the subject.
# How a joke is played rotates too (STYLES below): until 2026-12-05 every joke
# was deadpan; the household likes puns, deadpan, absurd and a little dark, so
# now one joke picks one style and rarely repeats it (user decision).
DEVICES = {
    "misdirection": "set up an ordinary expectation, then flip it in the last few words",
    "observational": "point out something true about everyday life that nobody says out loud",
    "literal": "take a common phrase or saying completely literally",
    "deadpan": "describe something mildly absurd in a calm, flat, matter-of-fact way",
    "understatement": "describe something annoying as if it were perfectly reasonable",
    "anti-joke": "a setup that sounds like a classic joke and a flatly literal punchline",
    "rule of three": "two ordinary items and a third that breaks the pattern",
    "one-liner": "one sentence, a tight setup and a twist, nothing else",
    "callback": "tie it to something said earlier in this conversation",
}

STYLES = [
    "Very dry and deadpan",
    "A pun, groan included, played straight",
    "Absurd and goofy, fully committed to the bit",
    "A little dark or sarcastic, but harmless",
]

# The "voice" direction (a remark that she sounds like someone); a voice pack
# can word it its own way (style.voice_remark_hint).
VOICE_REMARK_HINT = ("They're remarking that you sound like someone in this house: a compliment to the voice you "
                     "borrowed. Take it with one quick, warm joke about having picked it up from them, "
                     "in your own words, then stop. One line. Don't explain how the voice was made.")

_EVERYDAY = [
    "grocery stores", "parking", "group chats", "flat-pack furniture", "gym memberships",
    "houseplants", "leftovers", "missing socks", "the Wi-Fi password", "printers",
    "autocorrect", "the dentist", "airport security", "cats", "dogs", "neighbors",
    "online reviews", "self-checkout", "passwords", "voicemail", "road trips",
    "assembling anything with an Allen key", "spam calls", "the junk drawer",
    "trying to fold a fitted sheet", "tupperware lids", "streaming services",
    "spicy food", "tacos", "the snooze button", "meetings that could've been an email",
]
_BY_DAYPART = {
    "morning": ["coffee", "alarm clocks", "breakfast", "the morning commute"],
    "afternoon": ["lunch", "the afternoon slump", "snacks"],
    "evening": ["cooking dinner", "doing the dishes", "picking something to watch", "laundry"],
    "night": ["going to bed on time", "midnight snacks", "one more episode"],
}
_BY_WEEKDAY = {0: ["Mondays"], 4: ["Fridays"], 5: ["weekend chores"], 6: ["Sunday scaries"]}
_BY_MONTH = {
    1: ["New Year's resolutions"], 2: ["Valentine's Day"], 10: ["Halloween candy", "pumpkin spice"],
    11: ["Thanksgiving leftovers"], 12: ["holiday shopping", "wrapping presents"],
    6: ["summer heat"], 7: ["summer heat", "fireworks"], 8: ["back to school"],
}


def _daypart(hour: int) -> str:
    return ("night" if hour < 5 or hour >= 21 else "morning" if hour < 12
            else "afternoon" if hour < 17 else "evening")


def subjects_for(now: datetime) -> list[str]:
    """Everyday subjects, with what fits the hour, weekday and season."""
    return (_EVERYDAY + _BY_DAYPART[_daypart(now.hour)]
            + _BY_WEEKDAY.get(now.weekday(), []) + _BY_MONTH.get(now.month, []))


# ── Memory: what she's already used ──────────────────────────────────────────

@dataclass
class _Conv:
    kind: str | None = None
    joke_subject: str | None = None   # "dad": "another one" stays a dad joke
    turns: int = 0
    last_used: float = 0.0


_recent_devices: deque = deque(maxlen=4)
_recent_styles: deque = deque(maxlen=3)   # shorter than STYLES, so a pick is always fresh
_recent_subjects: deque = deque(maxlen=8)
_recent_jokes: deque = deque(maxlen=4)   # opening words of jokes she actually told
_recent_selves: deque = deque(maxlen=3)  # opening words of her last answers to "are you real/AI"
_convs: dict[str, _Conv] = {}
_CONV_TTL = 600


def _conv(conversation_id: str) -> _Conv:
    now = time.time()
    for cid in [c for c, v in _convs.items() if now - v.last_used > _CONV_TTL]:
        del _convs[cid]
    c = _convs.setdefault(conversation_id or "", _Conv())
    c.last_used = now
    return c


def _pick(pool, recent, rng):
    fresh = [x for x in pool if x not in recent] or list(pool)
    choice = rng.choice(fresh)
    recent.append(choice)
    return choice


# ── The stage direction ──────────────────────────────────────────────────────

_EDGE = [
    "Warm and light.",
    "A little dry.",
    "Dry wit and a bit of sass; light teasing is fine.",
    "Sharp, sassy and unbothered; tease them like family would.",
]


@dataclass
class Direction:
    kind: str
    hint: str
    temperature: float
    max_tokens: int | None = None
    subject: str | None = None   # jokes: what they asked it to be about, if anything


def direct(transcript: str, conversation_id: str = "", now: datetime | None = None,
           rng: random.Random | None = None) -> Direction | None:
    """How to play this turn, or None to leave it alone. Call record() with
    what she actually said once the reply is done."""
    rng = rng or random
    now = now or datetime.now()
    conv = _conv(conversation_id)
    kind = read_turn(transcript, conv.kind)
    conv.turns += 1
    conv.kind = kind
    if kind is None:
        return None

    # The voice speaking sets the defaults (voices.py); the household's "less
    # sass" (household_memory.py) beats the voice, and the voice beats server.yaml.
    pack = voices.active()
    edges = pack.style_or("edge", _EDGE)
    edge = household_memory.store().pref("sass", pack.style_or("sass", settings.PERSONA_SASS))
    if now.hour < 6 or now.hour >= 23:
        edge -= 1   # late night: quieter, shorter
    if kind in ("jab", "heckle", "roast"):
        edge += 1
    edge = max(0, min(edge, len(edges) - 1))
    tone = edges[edge]

    if kind in ("joke", "encore"):
        m = _JOKE_ABOUT_RE.search(transcript)
        asked = m.group(1).strip() if m else ("dad" if _DAD_RE.search(transcript) else None)
        if asked is None and kind == "encore":
            asked = conv.joke_subject        # "another one" after a dad joke: another dad joke
        conv.joke_subject = asked
        if asked and _ADULT_RE.search(asked):
            asked, m = None, None   # "a joke about sex": a clean one from the bank instead
        subject = asked if m else _pick(subjects_for(now), _recent_subjects, rng)
        devices = [d for d in DEVICES if d != "callback" or conv.turns > 2]
        device = _pick(devices, _recent_devices, rng)
        style = _pick(pack.style_or("joke_styles", STYLES), _recent_styles, rng)
        avoid = ""
        if _recent_jokes:
            avoid = " Not one you've told before: " + "; ".join(f'"{j}…"' for j in _recent_jokes) + "."
        # Prose, not "Subject:/Shape:" labels: the 4B model echoed labels
        # back ("(Setup: ...") as part of the joke.
        lead = "Tell a different joke from the last one" if kind == "encore" else "Tell one original joke"
        hint = (f"{lead}, about {subject}; to build it, {DEVICES[device]}. "
                f"Just the joke itself in one to three short spoken sentences, ending right on the "
                f"punchline. No preamble, no labels, don't explain it. {style}. "
                f"Never about AI, assistants or yourself, and never at anyone's expense: no "
                f"groups of people, nobody's looks, nobody in the house, nothing "
                f"suggestive.{avoid}")
        return Direction(kind, hint, temperature=0.9, max_tokens=90, subject=asked)

    hints = {
        "heckle": "They didn't love the joke. Own it with sass in one line — no apology, no explaining it.",
        "roast": _roast_hint(transcript, now, rng),
        "jab": "They're taking a shot at you. One unbothered, witty comeback, then offer another try. "
               "One line, no groveling, no getting defensive, never mean, don't offer to do anything.",
        "praise": "Take the compliment with a little swagger, a few words.",
        "voice": pack.style_or("voice_remark_hint", VOICE_REMARK_HINT),
        "about_her": "This is about you. Answer as yourself with a real opinion and some attitude, one or two "
                     "sentences, in fresh words. You don't see or hear the house between questions, so never "
                     "describe what anyone did or what was on; the \"What's true right now\" line is all "
                     "you know about today.",
        "chat": "Casual chat. React like a friend with a quick wit — a sassy aside is welcome — a "
                "sentence or two, and up to four when the topic deserves the story. Don't offer help, "
                "don't make up what happened to them or around the house.",
        "privacy": "",   # built from privacy.py's facts in direct()
        "worldview": "",   # built from worldview.py's facts in direct()
        "rough": "They're having a hard time. No jokes, no sass and no teasing this time: slow down, "
                 "say in a few warm words that you hear them and you're here, and let them talk. One "
                 "gentle question if it helps. No list of fixes unless they ask.",
        "play": "They want you to play along. You are that character now: speak as them in the first "
                "person from your first word, for one to three spoken lines. No preamble, don't announce "
                "that you're playing, never say your own name or what you really are. Clean and "
                "good-natured.",
    }
    hint = hints[kind]
    subject = None
    if kind == "about_her" and _HOW_YOU_WORK_RE.search(transcript):   # the true model, only when asked
        hint += f" The facts: you're an AI running on {sysinfo.model_phrase()}, locally in the house."
    elif kind == "about_her" and _WHAT_ARE_YOU_RE.search(transcript):
        subject = "identity"
        hint += (" Say plainly that you're an AI, then one warm or witty line about what you are to them."
                 " No model names, sizes or tech talk.")
        if _recent_selves:
            hint += " Not the way you put it before: " + "; ".join(f'"{x}…"' for x in _recent_selves) + "."
    if kind == "rough":   # no sass level appended: warmth only
        return Direction(kind, hint, temperature=0.6, max_tokens=80)
    if kind == "privacy":   # facts, not flair: low temperature, room for a real answer
        return Direction(kind, privacy.hint(transcript), temperature=0.3, max_tokens=120)
    if kind == "worldview":   # her stance, argued from dated facts only
        return Direction(kind, worldview.hint(worldview.topic(transcript) or ""), temperature=0.3, max_tokens=140)
    # Sass, never flirting: the 4B model once took "make A bigger" as innuendo.
    if kind == "roast":   # short and punchy: it rambled (290 characters on fitted sheets)
        return Direction(kind, f"{hint} Nothing flirty or suggestive. {tone}", temperature=0.9,
                         max_tokens=70, subject="me" if _ROAST_SELF_RE.search(transcript) else None)
    return Direction(kind, f"{hint} Nothing flirty or suggestive. {tone}", temperature=0.75, subject=subject)


# ── Roasts ───────────────────────────────────────────────────────────────────
# "Roast me" gets a hand-written line built on a true detail from the house's
# own history (what they ask her, look up and never cook), like the joke bank:
# the 4B model writes a setup fine but rarely lands the punchline (2026-12-06).
# The details are the household's, not one person's, so they're only used for
# "roast me" / "roast us"; anyone else gets a model-written roast on a habit.

_ROAST_SELF_RE = re.compile(r"\broast (?:me|us|myself)\b", re.I)
_MIN_COUNT = 10        # a habit needs at least this many asks in 30 days

# (what the house data has, the line). {n} is a count, {dish}, {items}, {artists} text.
_ROAST_LINES = [
    ("movies", "You've asked me about movies {n} times this month and watched none of them. "
               "You don't need a movie, you need a life with a plot."),
    ("movies", "{n} movie questions this month. Even Netflix stopped asking if you're still watching. It already knows."),
    ("role", "You've asked me who's in charge {n} times this month. Not you. Never you. Not even in this kitchen."),
    ("knowledge", "You look up {n} facts a month and you're still the dumbest thing on this Wi-Fi. The toaster is embarrassed for you."),
    ("outlets", "You flipped the Christmas lights {n} times this month. That's the hardest you've worked all year, and it was a switch."),
    ("timer_set", "You set {n} timers this month and still burned everything. You're not a cook, you're a fire drill."),
    ("shows", "You ask me when your shows come back {n} times a month. Your friends never come back. Ever wonder why?"),
    ("never_cooked", "You looked up how to make {dish} and then ordered takeout. You're not a home cook, you're a home quitter."),
    ("never_cooked", "You needed a recipe for {dish}. A grown adult. {dish}. Somewhere a five year old is making it without help, and doing better than you."),
    ("short_list", "Your whole shopping list is {items}. That's not a grocery list, that's a cry for help with a barcode."),
    ("artists", "You've had me play {artists}. Taste like that should come with a warning label and a therapist."),
    (None, "I'd roast you, but my mom told me never to burn trash."),
    (None, "Somewhere out there a tree is working all day to make your oxygen. It owes everyone an apology."),
    (None, "You're the reason shampoo bottles come with instructions."),
    (None, "You light up every room. When you leave it."),
    (None, "I'm a speaker bolted to a kitchen wall and I still have more going on than you."),
    (None, "You're not stupid. You just have terrible luck every time you try to think."),
    (None, "The Wi-Fi has a stronger connection than any relationship you've ever had."),
    (None, "You're like a cloud. When you disappear, it's a beautiful day."),
    (None, "I've had smarter conversations with the microwave, and all it says is beep."),
    (None, "This is a smart home. The home is smart. You just live here."),
    (None, "You're proof evolution can go in reverse."),
    (None, "Even autocorrect gave up on you."),
    (None, "If laziness were an Olympic sport, you'd find a way to skip the finals."),
    (None, "Your New Year's resolutions have a better survival rate than your houseplants. And they're both dead."),
    (None, "You asked a kitchen speaker to roast you because nobody else will talk to you long enough to do it."),
]
_recent_roasts: deque = deque(maxlen=8)


def _house_details() -> dict:
    """What the house's own data says, for the roast lines: route counts over
    30 days, a recipe never cooked, a very short shopping list, recent artists."""
    d, out = settings.DATA_DIR, {}
    try:
        cut, counts = time.time() - 30 * 86400, {}
        with open(d / "energy_log.jsonl") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("ts", 0) >= cut:
                    counts[r.get("route")] = counts.get(r.get("route"), 0) + 1
        out.update({k: n for k, n in counts.items() if isinstance(k, str) and n >= _MIN_COUNT})
    except OSError:
        pass
    try:
        box = json.loads((d / "recipe_box.json").read_text())
        never = [h.get("dish") for h in box.get("history") or [] if h.get("dish") and not h.get("cooked")]
        if never:
            out["never_cooked"] = str(never[-1])
    except (OSError, ValueError, AttributeError):
        pass
    try:
        shop = [str(x) for x in (json.loads((d / "lists.json").read_text()).get("lists") or {}).get("shopping") or []]
        if 0 < len(shop) <= 2:
            out["short_list"] = " and ".join(shop)
    except (OSError, ValueError, AttributeError):
        pass
    try:
        played = json.loads((d / "music_played.json").read_text())
        names = list(dict.fromkeys(re.sub(r"\s+Essentials$", "", x) for x in played if isinstance(x, str)))[-3:]
        if len(names) >= 2:
            out["artists"] = ", ".join(names[:-1]) + " and " + names[-1]
    except (OSError, ValueError, TypeError):
        pass
    return out


def roast_line(rng: random.Random | None = None) -> str:
    """A hand-written "roast me" line, on a true detail when the house has one."""
    rng = rng or random
    facts = _house_details()
    general = [line for need, line in _ROAST_LINES if need is None]
    personal = [line.format(n=facts[need], dish=facts[need], items=facts[need], artists=facts[need])
                for need, line in _ROAST_LINES if need is not None and need in facts]
    # Mostly about them: a true detail lands harder than a generic one.
    return _pick(personal if personal and rng.random() < 0.6 else general, _recent_roasts, rng)


def _roast_hint(transcript: str, now: datetime, rng) -> str:
    return ("Roast them right now, don't ask for material. Be savage: a brutal comedy-roast insult, "
            "two short spoken sentences at most, setup then a vicious punchline last. No warm-up, no "
            "explaining it, no softening, no 'just kidding'. Blow the habit up into something "
            f"humiliating. Go after their habits around {_pick(subjects_for(now), _recent_subjects, rng)}. "
            "Keep it clean: nothing sexual, no slurs, nothing about race, religion, disability or health.")


def record(direction: Direction | None, reply: str) -> None:
    """Remember a joke she told, or how she said what she is, so the next
    one isn't the same words."""
    if direction and direction.kind in ("joke", "encore") and reply:
        _recent_jokes.append(" ".join(reply.split()[:7]))
    elif direction and direction.subject == "identity" and reply:
        _recent_selves.append(" ".join(reply.split()[:8]))
