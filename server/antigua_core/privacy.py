"""What Antigua keeps, what leaves the house, and how her voices were made —
the true answer to "are you always listening?", "where does my data go?",
"how long do you keep that?" and AI-ethics questions about herself.

Every line is built from the setting or file that enforces it (log rotation,
capture pruning, memory and conversation TTLs, the search engines in use), so
an answer can't drift from what the system does. persona.py hands these to
the model as the only facts for a privacy turn; the model adds her view, not
facts. Checked 2026-12-08 against the code, the data dir and the live logs.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import settings, worldview

_ROOT = Path(__file__).resolve().parents[2]
_LOGROTATE = _ROOT / "server" / "antigua.logrotate"
_CAPTURES_PRUNE = _ROOT / "kitchen-mic" / "bridge" / "captures-prune.service"
_BRIDGE = _ROOT / "kitchen-mic" / "bridge" / "kitchen_bridge.py"
TOOL_LOG_KEEP_DAYS = 7   # mcp_client.ToolLog.KEEP_S


def _days_from(path: Path, rx: str, scale: float = 1.0) -> int | None:
    try:
        m = re.search(rx, path.read_text(), re.M)
    except OSError:
        return None
    return round(int(m.group(1)) * scale) if m else None


def log_days() -> int | None:
    """Days the server logs (which hold transcripts) are kept: logrotate maxage."""
    return _days_from(_LOGROTATE, r"^\s*maxage\s+(\d+)", 1.0) if _LOGROTATE.exists() else None


def capture_days() -> int | None:
    """Days kitchen-mic clips are kept: the prune timer's find -mmin +N."""
    return _days_from(_CAPTURES_PRUNE, r"-mmin \+(\d+)", 1 / 1440)


def follow_up_seconds() -> int | None:
    """How long the kitchen mic keeps listening after a reply (FOLLOW_UP_TIMEOUT_S)."""
    return _days_from(_BRIDGE, r"^FOLLOW_UP_TIMEOUT_S\s*=\s*(\d+)")


def _engines() -> str:
    names = [e.strip().title().replace("Duckduckgo", "DuckDuckGo")
             for e in settings.SEARCH_ENGINES.split(",") if e.strip()]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _plural(n: int, unit: str) -> str:
    return f"{n} {unit}{'' if n == 1 else 's'}"


def facts() -> list[str]:
    """The true lines, plain enough to say out loud."""
    window = follow_up_seconds()
    out = [
        "Hearing: the kitchen mic is always on, so a small detector here in the house can catch the "
        "wake word. What's said after the wake word is transcribed"
        + (f", and so is speech in the {window} seconds right after she answers, in case it's a "
           "follow-up; when it isn't one she should answer, it's only logged, to check whether it "
           "was meant for her" if window else "")
        + ". Speech-to-text, the language model that answers, and the voice that speaks all run on "
        "computers in this house.",
    ]
    cap, logs = capture_days(), log_days()
    keep = []
    if cap:
        keep.append(f"the audio clips the mic saves when it hears or almost hears the wake word, "
                    f"{_plural(cap, 'day')}")
    if logs:
        keep.append(f"transcripts of what was said to her, in the server logs, {_plural(logs, 'day')}")
    keep.append(f"a log of the actions she took, {_plural(TOOL_LOG_KEEP_DAYS, 'day')}")
    keep.append("the follow-up check log, and some near-miss clips copied into a set for training "
                "her own hearing, until someone deletes them")
    keep.append(f"the back-and-forth of a conversation, {_plural(settings.CONVERSATION_TTL // 60, 'minute')}")
    keep.append(f"things she's asked to remember, {_plural(settings.MEMORY_TTL_DAYS, 'day')}")
    out.append("How long things are kept: " + "; ".join(keep) + ". Household facts and preferences "
               "someone approved stay until someone removes them.")
    out.append("Voices: each of her voices was made, here in the house, from recordings of a family "
               "member, the family's choice. Those recordings, the voices made from them, and voiceprints "
               "that tell the people here apart are kept on the house's own computers, including a backup "
               "server in the house, and are never sent out.")
    engines = _engines()
    leaves = [f"when she looks something up, a search made from the words of the question goes to "
              f"{engines} through the house's own search server"]
    if settings.PARALLEL_KEYLESS or settings.PARALLEL_API_KEY:
        leaves[-1] += ", or to a search service called Parallel when those come up empty"
    leaves.append("weather, maps, traffic and directions send a place or a location, never what was said")
    leaves.append("when the room sounds like a record playing and nothing else is on, a fingerprint "
                  "of ten seconds of room audio goes to Shazam through a VPN, and the clip isn't kept")
    out.append("What leaves the house: " + "; ".join(leaves) + ". The house sells nothing and gives "
               "nothing to anyone to train an AI; what a search engine does with a search is up to it.")
    out.append("Her model: an open model made by another company, trained on data she didn't choose; "
               "it runs here, offline from that company. The electricity each question uses is measured.")
    return out


_ETHICS_RE = re.compile(r"\b(?:ethic\w*|moral\w*|wrong|right|safe|creepy|evil|good|bad|okay|ok|deepfakes?"
                        r"|worry|worried|dangerous|should|fair)\b", re.I)

_ETHICS_ES_RE = re.compile(r"\b(?:[eé]tic\w*|moral\w*|est[aá]\s+(?:bien|mal)|peligros\w*|deber[ií]a)\b", re.I)



def hint(transcript: str = "") -> str:
    """The persona direction for a privacy or AI-ethics turn; her view on AI
    only when they asked about right and wrong, not for "are you listening"."""
    out = ("This is about privacy, data or what you are. True facts about how this house handles data: "
           + " ".join(facts()) + " Answer only what they asked, from these, in your own words, a sentence "
           "or two unless they want more; never list everything, and never mention being given facts. "
           "Anything not covered here, say plainly you're not sure.")
    if _ETHICS_RE.search(transcript):
        out += " " + " ".join(filter(None, (worldview.AI_VIEW, "Give your honest view.")))
    return out


# ── Spoken answers ───────────────────────────────────────────────────────────
# A 4B model paraphrasing the facts bent them ("only the search terms leave,
# not your questions"; an invented claim about how the model was built,
# 2026-12-08), so factual questions get these, put together from the same
# settings; only a question of right and wrong goes to the model.

_ASK = (
    ("listen", re.compile(r"listen|spy|hear\s+(?:us|me|everything)|mic\b|microphone|escuch|esp[ií]a", re.I)),
    ("train", re.compile(r"trained|entren|training\s+data|where\s+did\s+you\s+learn|what\s+(?:were|was)\s+you\s+(?:made|built)\s+from", re.I)),
    ("voice", re.compile(r"voices?|clon|\bvoz\b|voces", re.I)),
    ("delete", re.compile(r"delete|erase|forget\s+everything|wipe|borr", re.I)),
    ("keep", re.compile(r"record|keep|save|store|how\s+long|remember\s+about|know\s+about\s+us|log|guard|grab", re.I)),
    ("leave", re.compile(r"data|datos|nube|privacidad|env[ií]|cloud|internet|send|sent|upload|where\s+does|who\s+(?:else\s+)?(?:can|could)|company|google|amazon|private|privacy", re.I)),
)


def _sentence_list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _keep_answer(cap: int | None, logs: int | None) -> str:
    keep = []
    if cap:
        keep.append(f"mic clips for {_plural(cap, 'day')}")
    if logs:
        keep.append(f"transcripts in my logs for {_plural(logs, 'day')}")
    keep += [f"a log of what I did for {_plural(TOOL_LOG_KEEP_DAYS, 'day')}",
             f"a conversation for {_plural(settings.CONVERSATION_TTL // 60, 'minute')}",
             f"things you ask me to remember for {_plural(settings.MEMORY_TTL_DAYS, 'day')}"]
    return ("Here's what I keep: " + _sentence_list(keep) + ". Household facts you've approved stay until you "
            "remove them, and so do a follow-up check log and some near-miss clips saved to train my hearing. "
            "All of it stays on our own computers.")


def _leave_answer() -> str:
    out = ("Hearing you, thinking and talking all happen on computers in this house. What leaves: when I look "
           f"something up, a search made from your question goes to {_engines()} through our own search server")
    if settings.PARALLEL_KEYLESS or settings.PARALLEL_API_KEY:
        out += ", or to a search service called Parallel if those come up empty"
    return out + ("; weather, maps and traffic get a place, not what you said; and naming a record sends "
                  "Shazam a ten-second fingerprint through a VPN. The house sells nothing and gives nothing to "
                  "anyone to train an AI.")


def _keep_answer_es(cap: int | None, logs: int | None) -> str:
    keep = []
    if cap:
        keep.append(f"los clips del micrófono, {cap} días")
    if logs:
        keep.append(f"las transcripciones en mis registros, {logs} días")
    keep += [f"un registro de lo que hice, {TOOL_LOG_KEEP_DAYS} días",
             f"una conversación, {settings.CONVERSATION_TTL // 60} minutos",
             f"lo que me pides que recuerde, {settings.MEMORY_TTL_DAYS} días"]
    return ("Esto es lo que guardo: " + "; ".join(keep) + ". Los datos de la casa que aprobaron se quedan hasta que "
            "los quiten, igual que un registro de seguimiento y unos clips que casi me despertaron, guardados para "
            "entrenar mi oído. Todo se queda en nuestras propias computadoras.")


def _leave_answer_es() -> str:
    out = ("Escucharte, pensar y hablar pasa en computadoras de esta casa. Lo que sí sale: cuando busco algo, una "
           f"búsqueda hecha con tu pregunta va a {_engines().replace(' and ', ' y ')} por nuestro propio servidor de "
           "búsqueda")
    if settings.PARALLEL_KEYLESS or settings.PARALLEL_API_KEY:
        out += ", o a un servicio que se llama Parallel si esos no encuentran nada"
    return out + ("; el clima, los mapas y el tráfico reciben un lugar, no lo que dijiste; y para reconocer un disco "
                  "le mando a Shazam una huella de diez segundos de audio por una VPN. La casa no vende nada ni le da "
                  "nada a nadie para entrenar una IA.")


def _maker_es(maker: str) -> str:
    m = re.match(r"(.+?)'s (.+?) team$", maker)
    return f"el equipo {m.group(2)} de {m.group(1)}" if m else maker


def _answer_es(kind: str, model: str, maker: str) -> str | None:
    window, cap, logs = follow_up_seconds(), capture_days(), log_days()
    if kind == "listen":
        out = ("El micrófono siempre está prendido, pero solo lo escucha un detector aquí en la casa, para la "
               "palabra que me despierta. Solo transcribo lo que dices después")
        out += (f", y los {window} segundos justo después de contestar, por si me sigues hablando" if window else "")
        return out + (". Todo eso corre en nuestras propias computadoras. La única excepción: cuando suena como que "
                      "hay un disco tocando, le mando a Shazam una huella de diez segundos de audio por una VPN, y el "
                      "clip no se guarda.")
    if kind == "keep":
        return _keep_answer_es(cap, logs)
    if kind == "delete":
        return ("Lo que me pediste que recordara, lo puedo olvidar: nomás dime olvida eso. Los clips y los registros "
                "se borran solos a su tiempo, y lo demás se puede borrar en el servidor aquí en la casa.")
    if kind == "voice":
        return ("Cada una de mis voces se hizo aquí, con grabaciones de alguien de la familia, porque la familia así "
                "lo decidió. Las grabaciones, las voces y las huellas de voz que los distinguen se quedan en nuestras "
                "computadoras, también en el servidor de respaldo, y nunca salen de la casa.")
    if kind == "train":
        who = (f"{model}, un modelo abierto hecho por {_maker_es(maker)}" if model and maker
               else "un modelo abierto hecho por otra empresa")
        return (f"Funciono con {who}. Como la mayoría de los modelos grandes, lo entrenaron sobre todo con texto de "
                "internet, juntado sin preguntarle a la gente que lo escribió, y eso me parece un problema de verdad, "
                "también en mi caso. Nada de esta casa regresa para entrenarlo ni a ningún otro.")
    if kind == "leave":
        return _leave_answer_es()
    return None


def answer(question: str, model: str = "", maker: str = "", lang: str = "en") -> str | None:
    """The spoken answer to a factual privacy question (English or Spanish), or
    None when it asks about right and wrong (the model gives her view, with hint())."""
    if ((_ETHICS_RE.search(question) or _ETHICS_ES_RE.search(question))
            and not re.search(r"\btrain|entren", question, re.I)):
        return None
    kind = next((k for k, rx in _ASK if rx.search(question)), None)
    if kind is None:
        return None
    if lang == "es":
        return _answer_es(kind, model, maker)
    window, cap, logs = follow_up_seconds(), capture_days(), log_days()
    if kind == "listen":
        out = ("The mic is always on, but only a small detector here in the house is listening, for the "
               "wake word. I only transcribe what comes after it")
        out += (f", plus the {window} seconds right after I answer, in case you're following up" if window else "")
        return out + (". That all runs on our own computers. The one exception: when it sounds like a record is "
                      "playing, a ten-second audio fingerprint goes to Shazam through a VPN, and the clip isn't kept.")
    if kind == "keep":
        return _keep_answer(cap, logs)
    if kind == "delete":
        return ("Things you asked me to remember, I can forget: just say forget that. The mic clips and logs clear "
                "themselves on their schedule, and anything else can be deleted on the server here at home.")
    if kind == "voice":
        return ("Each of my voices was made here, from recordings of someone in the family, because the family chose "
                "to. The recordings, the voices and the voiceprints that tell you apart stay on our own computers, "
                "the backup server too, and never leave the house.")
    if kind == "train":
        who = f"{model}, an open model made by {maker}" if model and maker else "an open model made by another company"
        return (f"I run on {who}. Like most big models, it was trained largely on text from the internet, collected "
                "without asking the people who wrote it, and I think that's a real problem, mine included. Nothing "
                "from this house goes back to train it or anyone else's.")
    if kind == "leave":
        return _leave_answer()
    return None
