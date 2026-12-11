"""Spoken openers ("Well," "Yeah," "Hm,") placed by code, not by the prompt
(voice packs Phase 3, the voice packs design notes).

The 4B model drifted on the prompt-only rule: some replies stacked two
("Well, yeah, so…"), and some conversations opened every reply the same way.
Now the pack's style sets how often one is added (filler_rate) and which
(fillers, fillers_es), and these rules hold whatever the model writes:

- only on conversational turns (the caller decides): never tasks, jokes or
  comebacks, where an opener would step on the punchline;
- at most one, at the start of the reply;
- never two replies in a row in one conversation.
"""

from __future__ import annotations

import random
import re
import time

DEFAULT = {"en": ["Well,", "Yeah,", "Hm,", "So,", "Oh,"],
           "es": ["Pues,", "Mmm,", "Bueno,", "Ay,"]}

_OPENER_WORDS = {
    "en": r"well|yeah|yep|so|hm+|oh|uh+|um+|eh|ah|mm+",
    "es": r"pues|bueno|mm+|ay|eh|este|o\s+sea|oye",
}
# Any run of openers at the start, each with its comma or pause: "Well, yeah, so, "
# / "Hm… " / "Uh — ". Without one it's a real word ("So many…", "Well done").
_LEAD = {lang: re.compile(rf"^\s*(?:(?:{w})\s*(?:,|—|–|…|\.\.\.)\s*)+", re.I)
         for lang, w in _OPENER_WORDS.items()}
# Words a reply can start with in lower case after an opener; anything else
# (a name, a place) is left alone and gets no opener.
_LOWERABLE = set("""
the a an it it's its that that's this these those there there's they they're they'd you you're
your yes no not nope nah yep sure probably maybe definitely absolutely honestly depends kind
sort pretty just only most some all both every nothing everything something anything one
what how why when where who which if because though but and or ok okay right really totally
not too very quite good great fine nice cool depends hard easy
el la los las lo un una es eso esa ese esto está no sí si que qué como cómo pero y o
también tampoco nada todo algo creo depende claro mira bien muy más
""".split())
_I = re.compile(r"^I(?:'m|'d|'ve|'ll)?\b")
_AGREE = re.compile(r"^(?:yes|yeah|yep|yup|no|nope|nah|sí|si|no)\b", re.I)

_IDLE_S = 600
_last: dict[str, tuple[bool, float]] = {}   # conversation -> (last reply had an opener, when)


def lead(text: str, lang: str = "en") -> str:
    """The opener run at the start of text ("Well, yeah, "), or ""."""
    m = _LEAD.get(lang, _LEAD["en"]).match(text)
    return m.group(0) if m and m.end() < len(text.rstrip()) else ""


def _strip_lead(text: str, lang: str) -> str:
    rest = text[len(lead(text, lang)):]
    return rest[:1].upper() + rest[1:] if rest else text


def shape(reply: str, conversation_id: str = "", *, lang: str = "en", rate: float = 0.0,
          choices: list[str] | None = None, heard: str = "", rng: random.Random | None = None) -> str:
    """The first sentence of a conversational reply, with zero or one opener."""
    rng = rng or random
    now = time.time()
    for cid in [c for c, (_, at) in _last.items() if now - at > _IDLE_S]:
        del _last[cid]
    had = _last.get(conversation_id, (False, 0))[0]
    if not reply.strip():
        return reply
    lang = lang if lang in _LEAD else "en"
    own = lead(reply, lang)
    if own:
        if had:
            out = _strip_lead(reply, lang)        # never two replies in a row
        else:                                     # keep only the first of a stack
            first = re.match(r"\s*([^\s,—–….]+)\s*(,|—|–|…|\.\.\.)", own)
            out = f"{first.group(1)}{first.group(2)} {_lower_first(reply[len(own):])}"
    elif not had and rate and rng.random() < rate:
        out = _add(reply, lang, choices or DEFAULT[lang], heard, rng)
    else:
        out = reply
    if conversation_id:
        _last[conversation_id] = (bool(lead(out, lang)), now)
    return out


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text and not _I.match(text) else text


def _add(reply: str, lang: str, choices: list[str], heard: str, rng) -> str:
    first = re.split(r"[\s,.!?…]+", reply.strip(), maxsplit=1)[0]
    if not (_I.match(reply.strip()) or first.lower() in _LOWERABLE):
        return reply                               # "Paris is…": no lower-casing a name
    pool = choices
    if _AGREE.match(reply.strip()):                # "Yeah, yes" / "Pues, sí" is fine, "Yeah, no" isn't
        pool = [c for c in choices if not _AGREE.match(c)] or choices
    if re.match(r"^\s*(?:what|who|where|when|which|how)\b", heard, re.I):
        pool = [c for c in pool if not re.match(r"(?i)yeah|yep", c)] or pool   # "What's…?" "Yeah, …" no
    # An opener whose words the reply already says ("Honestly, … and honestly, …")
    # sounds like a stutter: pick from the rest, or add none.
    said = set(re.findall(r"\w+", reply.lower()))
    pool = [c for c in pool if not set(re.findall(r"\w+", c.lower())) & said]
    if not pool:
        return reply
    opener = rng.choice(pool).strip()
    if opener[-1] not in ",…—":
        opener += ","
    return f"{opener} {_lower_first(reply.strip())}"
