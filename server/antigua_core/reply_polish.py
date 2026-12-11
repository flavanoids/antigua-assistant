"""Spoken-reply hygiene, shared by the primary and the fallback server.

The model writes for the ear, but a 4B model has habits that the prompt
alone doesn't break (the chat quality design notes):

- it names where an answer came from ("Based on the search results, …"),
  because the grounding instructions it was given talk about "the text";
- it opens by asking the question back ("What's up? I'm just …");
- in Spanish it drifts into Spain's words ("¿vale?") from its training mix.

The causes are fixed where they start (the grounding wording, the persona
directions, the prompt). This module is the safety net after them, and the
detector the eval (server/scripts/chat_eval.py) counts with. Each rule is
about how something is said (a provenance clause, a restated question, a
regional word), never about what is said, so no reply is ever canned here.

Everything is regex and set work on one sentence: microseconds, no model
calls. polish() fails open: on any error the sentence is spoken as it came.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger("antigua_core")

# ── Provenance: "the search results say …" ──────────────────────────────────

# The cause, for the grounding prompts (caches.py, knowledge.py): instructions
# that say "use only the text above" get "the text says" back, because the 4B
# model repeats an instruction's nouns in its answer. They talk about what she
# found instead, and end with this.
SAY_AS_KNOWN = ("Say it the way you'd say something you know: never mention looking it up, "
                "searching, results, articles, text, snippets or sources.")

_SOURCE = (r"(?:(?:web\s+)?search(?:\s+results?)?|results|text|article|passage|snippets?|sources?"
           r"|encyclopedia(?:\s+(?:article|entry))?|headlines?|info(?:rmation)?|data)")
_DET = r"(?:the|this|that|these|those|my|our)"
# Verbs whose object is a clause: "the text says the release is …" → "The release is …".
_CLAUSE_VERB = (r"(?:says?|states?|notes?|explains?|shows?|indicates?|suggests?|confirms?|reports?"
                r"|tells\s+us|points\s+out|has\s+it)")
# Verbs whose object is usually a noun phrase: only a clause when "that" follows.
_NOUN_VERB = r"(?:mentions?|lists?|includes?|describes?|covers?|says?)"

_LEAD_RES = (
    # "Based on the search results, …", "According to the article, …", "From what I found, …"
    re.compile(rf"^(?:based\s+on|according\s+to|going\s+by|judging\s+by|per|from)\s+{_DET}\s+{_SOURCE}"
               r"(?:\s+(?:i|you|we)\s+(?:found|have|got|pulled\s+up|looked\s+up|gave\s+me))?\s*,\s*", re.I),
    re.compile(r"^from\s+what\s+i\s+(?:found|can\s+see|read|looked\s+up)\s*,\s*", re.I),
    # "The text says (that) …"
    re.compile(rf"^{_DET}\s+{_SOURCE}\s+{_CLAUSE_VERB}\s*(?:that\s+|,\s*)?(?=\S)", re.I),
    # "The search results mention that …"
    re.compile(rf"^{_DET}\s+{_SOURCE}\s+{_NOUN_VERB}\s+that\s+", re.I),
)
# Anywhere in a sentence: "…, according to the search results." / "…in the search results."
_INNER_RES = (
    re.compile(rf",?\s+(?:according\s+to|based\s+on|per)\s+{_DET}\s+{_SOURCE}(?=\s*[.!?,]|$)", re.I),
    re.compile(r"\s+in\s+(?:the|my|these)\s+(?:web\s+)?search\s+results(?=\s*[.!?,]|$)", re.I),
    re.compile(r"\s+in\s+(?:the|this)\s+(?:text|article|passage|snippets?)(?=\s*[.!?,]|$)", re.I),
)
# Detector only (the eval and the log): any mention of searching as the source.
_PROVENANCE_ANY_RE = re.compile(
    rf"\b(?:based\s+on|according\s+to)\s+{_DET}\s+{_SOURCE}\b"
    rf"|\b{_DET}\s+(?:(?:web\s+)?search\s+results?|text|snippets?|passage)\s+(?:{_CLAUSE_VERB}|{_NOUN_VERB})\b"
    r"|\bin\s+the\s+(?:web\s+)?search\s+results\b"
    r"|\b(?:i|we)\s+(?:just\s+)?(?:looked\s+(?:it\s+)?up|searched|found\s+online)\b|\bfrom\s+what\s+i\s+found\b",
    re.I)


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def strip_provenance(sentence: str) -> str:
    """The sentence without the clause naming where its fact came from.
    Leaves it alone when cutting would leave nothing to say."""
    out = sentence
    for rx in _LEAD_RES:
        m = rx.match(out)
        if m and m.end() < len(out):
            out = _cap(out[m.end():])
    for rx in _INNER_RES:
        out = rx.sub("", out)
    return out if re.search(r"\w", out) else sentence


def has_provenance(text: str) -> bool:
    """Detector: does the text name searching or a text as its source."""
    return bool(_PROVENANCE_ANY_RE.search(text))


# ── Echo: asking the question back ──────────────────────────────────────────

# Function words and the words that flip between speaker and listener: "can
# you roleplay as X?" and "you want me to roleplay as X?" share their content.
_STOP = frozenset("""
a an the and or but so of to in on at for with from by about as is are was were be been am
do does did can could would will shall should may might must have has had i me my mine you
your yours we us our it its this that these those there here what what's whats who whom
which when where why how if then just really like oh hey okay ok well um uh hm hmm yeah
want wanna gonna going get got some any up down out
""".split())
_WORD_RE = re.compile(r"[a-záéíóúñü0-9']+", re.I)


def _content(text: str) -> set[str]:
    return {w.strip("'") for w in _WORD_RE.findall(text.lower())} - _STOP - {""}


def _norm(text: str) -> str:
    return " ".join(_WORD_RE.findall(text.lower()))


def is_echo(sentence: str, heard: str) -> bool:
    """A question that only asks back what they said ("What's up?",
    "You want me to sing?"). Only questions count: a statement that reuses
    their words ("The sky is blue.") is an answer."""
    if not heard or not sentence.rstrip().endswith("?"):
        return False
    if _norm(sentence) == _norm(heard):
        return True
    said, asked = _content(sentence), _content(heard)
    if not said or not asked:
        return False
    return len(said - asked) <= 1 and len(said & asked) / len(said) >= 0.6


# ── Spanish: Mexican, not Spain ─────────────────────────────────────────────
# Unambiguous Spain-only words → the Mexican ones. Data, not replies: extend
# the table, not the code. Only whole words, case kept.
_ES_MX: dict[str, str] = {
    "guay": "padre", "guays": "padres",
    "móvil": "celular", "móviles": "celulares",
    "ordenador": "computadora", "ordenadores": "computadoras",
    "coche": "carro", "coches": "carros",
    "zumo": "jugo", "zumos": "jugos",
    "patata": "papa", "patatas": "papas",
    "gafas": "lentes",
    "enfadado": "enojado", "enfadada": "enojada", "enfadados": "enojados", "enfadadas": "enojadas",
    "aparcar": "estacionar", "conducir": "manejar",
    "vosotros": "ustedes", "vosotras": "ustedes",
    "vuestro": "su", "vuestra": "su", "vuestros": "sus", "vuestras": "sus",
    # "coger" is vulgar in Mexico: always "agarrar".
    "coger": "agarrar", "cojo": "agarro", "coges": "agarras", "coge": "agarra",
    "cogemos": "agarramos", "cogen": "agarran", "cogí": "agarré", "cogió": "agarró",
}
_ES_MX_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _ES_MX), key=len, reverse=True)) + r")\b",
                       re.I)
# "vale" as "okay" only (not "vale la pena", "vale cien pesos"): a tag or a reply on its own.
_VALE_RE = re.compile(r"(¿\s*)?\bvale\b(?=\s*[?!.,]|\s*$)", re.I)
_APETECE_RE = re.compile(r"\b(te|le|les|me|nos)\s+apetece(n)?\b", re.I)


def _same_case(new: str, old: str) -> str:
    return new.upper() if old.isupper() and len(old) > 1 else _cap(new) if old[:1].isupper() else new


def mexican_spanish(sentence: str) -> str:
    """Spain's words swapped for Mexico's in a Spanish sentence."""
    out = _ES_MX_RE.sub(lambda m: _same_case(_ES_MX[m.group(1).lower()], m.group(1)), sentence)
    out = _VALE_RE.sub(lambda m: (m.group(1) or "") + _same_case("va", m.group(0).lstrip("¿ ")), out)
    return _APETECE_RE.sub(lambda m: f"{_same_case('se', m.group(1))} {m.group(1).lower()} "
                           f"antoja{m.group(2) or ''}", out)


def spain_words(text: str) -> list[str]:
    """Detector: the Spain-only words in a text (for the eval and the log)."""
    found = [m.group(1) for m in _ES_MX_RE.finditer(text)]
    found += [m.group(0).strip("¿ ") for m in _VALE_RE.finditer(text)]
    found += [m.group(0) for m in _APETECE_RE.finditer(text)]
    return found


# ── Empty words: openers that say nothing, asking back twice ─────────────────
# The 2026-12-08 log review: with the pack openers off, the model still opens
# with its own ("Honestly, …", "¡Qué buena pregunta! …", "That sounds like a
# fun idea!" to a question) and asks back twice ("¿Y tú? ¿Qué tal estás tú?").

# A leading word that only fills: dropped, the sentence kept.
_FILLER_LEAD_RE = re.compile(
    r"^\s*(?:honestly|literally|basically|okay\s+so|oh\s+my\s+god|like|o\s+sea|la\s+neta)\s*"
    r"(?:,|—|–|\.\.\.|…)\s*(?=\S)", re.I)

# A whole sentence that answers nothing: held, and dropped when more follows.
_EMPTY_OPENER_RE = re.compile(
    r"^\W*(?:honestly|(?:that'?s\s+a\s+|what\s+a\s+)?(?:great|good|fun)\s+question"
    r"|(?:oh,?\s+)?(?:that\s+)?sounds\s+like\s+(?:a\s+)?(?:fun|great|good)\s+(?:idea|plan|question)"
    r"|qu[eé]\s+buena\s+(?:pregunta|idea)|(?:ay,?\s+)?qu[eé]\s+buena\s+idea|oye"
    r"|qu[eé]\s+bueno\s+que\s+(?:me|te)\s+preguntan?"
    r"|(?:qu[eé]\s+tal|buenas|hola|hey|qu[eé]\s+onda)(?:,?\s+(?:qu[eé]\s+tal|amor|t[uú]))?)\W*$", re.I)
# Greetings stay when they answer one.
_GREETING_WORD_RE = re.compile(r"^\W*(?:qu[eé]\s+tal|buenas|hola|hey|qu[eé]\s+onda)\b", re.I)
_HEARD_GREETING_RE = re.compile(
    r"\b(?:qu[eé]\s+(?:onda|tal|pasa)|hola|buen[oa]s|c[oó]mo\s+est[aá]s|hi|hello|hey|what'?s\s+up"
    r"|how\s+are\s+you|good\s+(?:morning|afternoon|evening))\b", re.I)

_ASK_BACK_RE = re.compile(
    r"^\W*(?:(?:and|how\s+about|what\s+about)\s+you|how\s+(?:are|about)\s+you(?:\s+doing)?"
    r"|how(?:'s|\s+was|\s+is)\s+your\s+day(?:\s+going)?"
    r"|y\s+t[uú](?:\s+qu[eé]\s+tal)?|(?:y\s+)?(?:t[uú]\s+)?qu[eé]\s+tal(?:\s+(?:t[uú]|est[aá]s(?:\s+t[uú])?|que\s+est[aá]s))?"
    r"|(?:y\s+)?c[oó]mo\s+(?:est[aá]s|te\s+va)(?:\s+(?:t[uú]|a\s+ti))?)\W*$", re.I)


def strip_filler_lead(sentence: str) -> str:
    """ "Honestly, it's a crime." -> "It's a crime." """
    m = _FILLER_LEAD_RE.match(sentence)
    return _cap(sentence[m.end():]) if m else sentence


def is_empty_opener(sentence: str, heard: str = "") -> bool:
    """A sentence that answers nothing ("¡Qué buena pregunta!", "Honestly?").
    A greeting counts only when they didn't greet."""
    if not _EMPTY_OPENER_RE.match(sentence or ""):
        return False
    return not (_GREETING_WORD_RE.match(sentence) and _HEARD_GREETING_RE.search(heard or ""))


def is_ask_back(sentence: str) -> bool:
    """ "¿Y tú?" / "How about you?": fine once a reply, a stutter twice."""
    return bool(_ASK_BACK_RE.match(sentence or ""))


# ── Unasked dates on a looked-up answer ─────────────────────────────────────
# "Jensen Huang has been the CEO of Nvidia since November 23, 2026." The
# snippets carry article dates, and the 4B model hangs one on the answer as a
# "since" (wrong in 2 of 4 probes, 2026-12-08). Only when they didn't ask when.

_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December"
          r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.?")
_DATE = rf"(?:{_MONTH}(?:\s+\d{{1,2}}(?!\d)(?:st|nd|rd|th)?)?(?:,?\s+\d{{4}})?|\d{{4}})"
_ASKS_WHEN_RE = re.compile(r"\b(?:when|since|how\s+long|what\s+(?:year|date|day)|cu[aá]ndo|desde)\b", re.I)
_UNASKED_DATE_RES = (
    # ", and she's been in office since October 2024" / ", who has been in office since …"
    re.compile(rf",?\s+(?:and\s+(?:she|he|they|it)|who)(?:'s|\s+has|\s+have)\s+been\s+[^,.;!?]*?"
               rf"\s+since\s+{_DATE}", re.I),
    # ", who took office on October 10th" / ", who became CEO in 2015"
    re.compile(rf",\s+who\s+(?:took\s+office|became\s+[^,.;!?]*?|was\s+(?:elected|appointed|named|sworn\s+in)"
               rf"[^,.;!?]*?)\s+(?:on|in)\s+{_DATE}", re.I),
    # "… since November 23, 2026"
    re.compile(rf",?\s+since\s+{_DATE}", re.I),
)


# A short factual question ("Who is the CEO of Anthropologie?", "How tall is
# Everest?"): its looked-up answer is one sentence. What the model adds after
# it is unasked, and on 2026-12-08 it was invented ("She's the one who took
# over from Nordstrom's sales floor"). "Tell me about", "why", "how does" are
# not factoids: those keep their sentences.
_FACTOID_RE = re.compile(
    r"^\W*(?:(?:who|which|where|when)\b|what(?:'s|\s+is|\s+was|\s+are)\s+the\s+\w+\s+of\b"
    r"|what(?:'s|\s+is)\s+the\s+capital\b|how\s+(?:tall|old|far|big|many|much|long|high|deep)\b)", re.I)


def is_factoid(heard: str) -> bool:
    """A short who/which/where/when-style question with a one-sentence answer."""
    return bool(heard) and len(heard.split()) <= 12 and bool(_FACTOID_RE.match(heard))


def strip_unasked_dates(sentence: str, heard: str) -> str:
    """A looked-up answer without the date nobody asked for."""
    if not heard or _ASKS_WHEN_RE.search(heard):
        return sentence
    out = sentence
    for rx in _UNASKED_DATE_RES:
        out = rx.sub("", out)
    return out if re.search(r"\w", out) else sentence


# ── The pass over each sentence ─────────────────────────────────────────────

@dataclass
class Polished:
    """A sentence ready to speak, and which rules changed it."""

    text: str
    notes: list[str] = field(default_factory=list)   # what changed, for the log and the eval


def polish(sentence: str, *, lang: str = "en", heard: str = "", grounded: bool = False) -> Polished:
    """One sentence, ready to speak. Fails open: on any error, unchanged.
    heard and grounded (a looked-up answer) turn on the unasked-date rule."""
    try:
        notes = []
        out = strip_provenance(sentence)
        if out != sentence:
            notes.append("provenance")
        lead = strip_filler_lead(out)
        if lead != out:
            notes.append("filler")
            out = lead
        if grounded:
            dated = strip_unasked_dates(out, heard)
            if dated != out:
                notes.append("date")
                out = dated
        if lang == "es":
            mx = mexican_spanish(out)
            if mx != out:
                notes.append("spain")
                out = mx
        if notes:
            log.info("Polish %s: %r -> %r", "+".join(notes), sentence, out)
        return Polished(out, notes)
    except Exception:   # hygiene must never cost the reply
        log.warning("Polish failed on %r", sentence, exc_info=True)
        return Polished(sentence)
