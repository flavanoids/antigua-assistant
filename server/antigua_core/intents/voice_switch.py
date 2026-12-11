"""Voice switching (voice packs, the voice packs design notes, Phase 2).

"switch to Ana's voice", "let me talk to Ana", "cambia a la voz de Ana",
"go back to your normal voice", "what voices do you have", "whose voice is this".
parse() only reads the words; the pipeline checks the name against the packs.
"""

import re

# (kind, name). kind: switch | ask (a bare name, a switch only if it's a pack) |
# back | back_bare (only when a voice is switched in) | list | who |
# default (make it the house voice, alerts too: voice_offer.py, 2026-12-07)
_NAME = r"([a-záéíóúñü][a-záéíóúñü'’ .-]{0,30}?)"
_POSS = r"(?:['’]s|s)?"
_PATTERNS = (
    ("back", re.compile(
        r"\b(?:go|switch|change|come)\s+back\s+to\s+(?:your\s+(?:normal|usual|regular|own|old|original|default)"
        r"(?:\s+voice)?|(?:normal|usual|regular|original|default)\s+voice)\b"
        r"|\b(?:use|back\s+to)\s+your\s+(?:normal|usual|regular|own|old|original|default)\s+voice\b"
        r"|\bswitch\s+(?:your\s+voice|voices)\s+back\b"
        r"|\bvuelve\s+a\s+(?:la|tu)\s+voz\s+(?:normal|de\s+siempre|original)\b", re.I)),
    # Only when a voice is switched in: otherwise these are about something else.
    ("back_bare", re.compile(
        r"^(?:ok(?:ay)?,?\s+)?(?:(?:go|change)\s+back\s+to\s+normal|switch\s+back(?:\s+to\s+normal)?"
        r"|back\s+to\s+normal)\W*$", re.I)),
    ("list", re.compile(
        r"\b(?:what|which)\s+(?:other\s+)?voices\s+(?:do\s+you\s+have|can\s+you\s+(?:do|use)|are\s+there|have\s+you\s+got)\b"
        r"|\b(?:list|name)\s+(?:your|the)\s+voices\b"
        r"|\bqu[eé]\s+voces\s+(?:tienes|hay|puedes)\b", re.I)),
    ("who", re.compile(
        r"\bwhose\s+voice\s+(?:is\s+(?:this|that)|are\s+you\s+using)\b"
        r"|\bwhat\s+voice\s+are\s+you\s+using\b"
        r"|\bde\s+qui[eé]n\s+es\s+(?:esta|esa)\s+voz\b", re.I)),
    ("default", re.compile(
        rf"\buse\s+{_NAME}['’]s\s+voice\s+(?:from\s+now\s+on|for\s+good|all\s+the\s+time|always)\b"
        rf"|\b(?:make|set)\s+{_NAME}{_POSS}\s+voice\s+(?:the|your|my|our)\s+(?:house|default|main|usual|normal|regular)"
        rf"\s+voice\b"
        rf"|\busa\s+la\s+voz\s+de\s+{_NAME}\s+(?:desde\s+ahora|de\s+ahora\s+en\s+adelante|siempre|para\s+siempre)\b",
        re.I)),
    ("switch", re.compile(
        rf"\b(?:switch|change|swap)\s+(?:your\s+voice\s+|voices\s+)?(?:over\s+)?to\s+{_NAME}{_POSS}\s+voice\b"
        rf"|\b(?:use|do|try|talk\s+(?:in|with)|speak\s+(?:in|with))\s+{_NAME}['’]s\s+voice\b", re.I)),
    ("switch", re.compile(
        rf"\b(?:cambia(?:r)?|pon(?:er)?|usa(?:r)?)\s+(?:a\s+)?(?:la\s+)?voz\s+(?:a\s+la\s+)?de\s+{_NAME}\W*$"
        rf"|\bhabla\s+con\s+la\s+voz\s+de\s+{_NAME}\W*$", re.I)),
    ("ask", re.compile(
        rf"\b(?:let\s+me\s+(?:talk|speak)\s+(?:to|with)|put|switch\s+(?:voices\s+)?to|quiero\s+hablar\s+con|pon(?:me)?\s+a)\s+{_NAME}"
        r"(?:\s+on)?\W*$", re.I)),
)


def parse(text: str):
    """(kind, name or None) for a voice-switch request, else None."""
    text = (text or "").strip()
    for kind, rx in _PATTERNS:
        m = rx.search(text)
        if m:
            name = next((g for g in m.groups() if g), None) if rx.groups else None
            return kind, name.strip(" .'’") if name else None
    return None
