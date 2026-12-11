"""Guided voice recognition training: "Alexa, improve voice recognition" (plan:
the voice training design notes).

Antigua talks someone through recording their voice from three spots in the
room: up close, about 10 feet away and across the room. Each recording is
started by a countdown and a beep. The kitchen bridge opens a fixed window
when the beep has played (`capture` in a reply), scores the wake word in it
exactly as it would live, and sends the clip back as its own turn. At the end
the clips become the person's voice profile (speaker_id.SpeakerProfiles), and
Antigua says how well she heard the wake word from each spot.

The same module answers "keep improving voice recognition", "change my voice name",
"remove my voice", "who am I?" and "whose voices do you know?".

Rules (user decisions 2026-12-04):
  - By voice, a person can remove or rename only their own voice: Antigua
    must recognise them first. An admin removes any profile with
    server/scripts/enroll_speaker.py, never by voice.
  - Guests train and keep training the same as household members.

No torch here: the fallback server imports antigua_core without it. The
embedding comes in through `analyze` (antigua_server.analyze_voice_clip).
"""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Callable

log = logging.getLogger("antigua_core")

SPOTS = (
    {"id": "near", "label": "Arm's length", "hint": "About an arm's length from the mic"},
    {"id": "mid", "label": "10 feet away", "hint": "About three big steps back"},
    {"id": "far", "label": "Across the room", "hint": "Where you'd usually call from"},
)
WAKES_PER_SPOT = 3
SENTENCES_PER_SPOT = (2, 1, 1)
MORE_WAKES_PER_SPOT = 2          # "keep training": a shorter round
WAKE_SECONDS = 2.5
SENTENCE_SECONDS = 5.0
READY_WINDOW_S = 30              # time to walk to the next spot and say "ready"
ANSWER_WINDOW_S = 15             # name, yes/no, language
MAX_RETRIES = 2
SESSION_TTL_S = 600
MIN_SPEECH_S = 0.25              # less than this in a window = nothing said
MAX_CLIPS = 60                   # per person, newest kept
OTHER_VOICE_SIM = 0.25           # below this, check whether it's a known other voice
COUNTDOWN = "Three. Two. One."

SENTENCES = {
    "en": ("What's the weather like tomorrow?", "Set a timer for ten minutes.",
           "Play some music in the kitchen.", "What time does the store close today?"),
    "es": ("¿Cómo va a estar el clima mañana?", "Pon un temporizador de diez minutos.",
           "Pon música en la cocina.", "¿A qué hora cierra la tienda hoy?"),
}
LANG_WORDS = {"en": "English", "es": "Spanish", "both": "English and Spanish"}
COUNTDOWNS = {"en": COUNTDOWN, "es": "Tres. Dos. Uno."}

# ── What Antigua says, in English and casual Mexican Spanish ───────────────
# A session talks in the language it was started in ("Alexa, entrena mi voz"
# → Spanish), and switches if the person then picks only the other language.
# Written by hand, not run through the translator: the same words every time,
# no LLM wait between steps.

SAY = {
    "intro": (
        "Sure, let's teach me to recognize your voice. It takes about three minutes. I'll ask you to say the "
        "wake word a few times from different spots, so I can recognize you and hear you from "
        "anywhere in the room. You can say stop at any time. First, what's your name?",
        "¡Va! Vamos a enseñarme a reconocer tu voz. Toma como tres minutos. Te voy a pedir que digas la "
        "palabra de activación unas cuantas veces desde distintos lugares, para reconocerte y "
        "oírte desde cualquier parte del cuarto. Puedes decir para en cualquier momento. "
        "Primero, ¿cómo te llamas?"),
    "already": ("I already know your voice, {name}. Want to improve it, or start over?",
                "Ya conozco tu voz, {name}. ¿La mejoramos o empezamos de nuevo?"),
    "who_yes": ("You sound like {name}.", "Me suena a que eres {name}."),
    "who_unsure": ("I'm not sure who you are. If you'd like me to learn to recognize you, say: "
                   "Alexa, improve voice recognition.",
                   "No estoy segura de quién eres. Si quieres que aprenda a reconocerte, di: "
                   "Alexa, mejora el reconocimiento de voz."),
    "list_none": ("I don't know anyone's voice yet. Say: Alexa, improve voice recognition.",
                  "Todavía no conozco la voz de nadie. Di: Alexa, mejora el reconocimiento de voz."),
    "clone_offer": ("Training me to speak in your voice is done from your phone, and that's coming "
                    "soon. For now, I can learn to recognize your voice, so I know who's talking. "
                    "Want to do that?",
                    "Entrenarme para hablar con tu voz se va a hacer desde tu celular, y ya casi "
                    "está. Por ahora puedo aprender a reconocer tu voz, para saber quién habla. "
                    "¿Quieres hacerlo?"),
    "clone_no": ("Okay. When you want, say: Alexa, improve voice recognition.",
                 "Va. Cuando quieras, di: Alexa, mejora el reconocimiento de voz."),
    "list_one": ("I know 1 voice: {listed}.", "Conozco una voz: la de {listed}."),
    "list_many": ("I know {n} voices: {listed}.", "Conozco {n} voces: {listed}."),
    "keep_ok": ("This is {name}, right?", "Eres {name}, ¿verdad?"),
    "keep_who": ("I'm not sure whose voice this is. What's your name?",
                 "No estoy segura de quién eres. ¿Cómo te llamas?"),
    "rename_nobody": ("I can't tell who's talking, so I can't change a voice name. Come a little "
                      "closer to the mic and try again.",
                      "No sé quién está hablando, así que no puedo cambiar el nombre de una voz. "
                      "Acércate tantito al micrófono e intenta otra vez."),
    "rename_check": ("I'll call you {new} instead of {old}. Is that right?",
                     "Te voy a decir {new} en vez de {old}. ¿Está bien?"),
    "rename_ask": ("You're {name}. What should I call you instead?",
                   "Eres {name}. ¿Cómo quieres que te diga?"),
    "remove_none": ("I don't have a voice saved for {who}.", "No tengo guardada la voz de {who}."),
    "remove_nobody": ("I can't tell who's talking, and only the person a voice belongs to can "
                      "remove it. Come a little closer to the mic and try again.",
                      "No sé quién está hablando, y solo la persona dueña de una voz la puede "
                      "borrar. Acércate tantito al micrófono e intenta otra vez."),
    "remove_other": ("Only {target} can remove their own voice.",
                     "Solo {target} puede borrar su propia voz."),
    "remove_check_clone": ("This deletes {poss} voice profile and recordings, and the copy of your "
                           "voice I speak with. I won't recognize you or sound like you anymore. "
                           "Are you sure?",
                           "Esto borra el perfil de voz y las grabaciones de {name}, y también la "
                           "copia de tu voz con la que hablo. Ya no te voy a reconocer ni a sonar "
                           "como tú. ¿De verdad quieres borrarla?"),
    "remove_check": ("This deletes {poss} voice profile and recordings. I won't recognize you "
                     "anymore. Are you sure?",
                     "Esto borra el perfil de voz y las grabaciones de {name}. Ya no te voy a "
                     "reconocer. ¿De verdad quieres borrarla?"),
    "name_again": ("Sorry, I didn't get your name. What should I call you?",
                   "Perdón, no entendí tu nombre. ¿Cómo te digo?"),
    "name_check": ("I heard {name}. Is that right?", "Escuché {name}. ¿Está bien?"),
    "name_retry": ("Okay. What's your name? Just the name is fine.",
                   "Okay. ¿Cómo te llamas? Nada más el nombre."),
    "name_yesno": ("Is {name} right? Yes or no.", "¿Sí es {name}? Sí o no."),
    "replace_q": ("I already have a voice saved for {name}. Should I replace it with this one?",
                  "Ya tengo una voz guardada para {name}. ¿La cambio por esta?"),
    "replace_no": ("Okay, I'll leave that one alone. What name should I use instead?",
                   "Va, esa la dejo como está. ¿Qué nombre uso entonces?"),
    "replace_yesno": ("Should I replace the voice saved for {name}? Yes or no.",
                      "¿Cambio la voz guardada de {name}? Sí o no."),
    "existing_choose": ("Say improve it, or start over.", "Di mejorarla, o empezar de nuevo."),
    "language_again": ("English, Spanish, or both?", "¿Inglés, español o los dos?"),
    "language_got": ("{which}, got it. ", "{which}, va. "),
    "ready_again": ("Say ready when you're there.", "Di listo cuando estés ahí."),
    "again_that": ("Let's try that one again. ", "Vamos a repetir esa. "),
    "nothing_saved": ("Okay, nothing was saved.", "Va, no guardé nada."),
    "keep_name_q": ("Sorry. What's your name?", "Perdón. ¿Cómo te llamas?"),
    "keep_yesno": ("Are you {name}? Yes or no.", "¿Eres {name}? Sí o no."),
    "keep_unknown": ("I don't have a voice saved for {name} yet. To start one, say: Alexa, improve "
                     "voice recognition.",
                     "Todavía no tengo guardada la voz de {name}. Para empezar, di: Alexa, "
                     "mejora el reconocimiento de voz."),
    "that_name": ("that name", "ese nombre"),
    "rename_new_q": ("What name should I use?", "¿Qué nombre uso?"),
    "rename_retry": ("Okay. What should I call you?", "Okay. ¿Cómo te digo?"),
    "rename_yesno": ("Should I call you {new}? Yes or no.", "¿Te digo {new}? Sí o no."),
    "rename_taken": ("Someone's voice is already saved as {new}, so I kept {old}.",
                     "Ya hay una voz guardada como {new}, así que dejé {old}."),
    "rename_done": ("Done. I'll call you {new} now.", "Listo. Ahora te digo {new}."),
    "remove_kept": ("Okay, I kept your voice.", "Va, dejé tu voz."),
    "remove_done_clone": ("Done. I removed {poss} voice, and I won't speak in it anymore.",
                          "Listo. Borré la voz de {name}, y ya no voy a hablar con ella."),
    "remove_done": ("Done. I removed {poss} voice. I won't recognize you anymore.",
                    "Listo. Borré la voz de {name}. Ya no te voy a reconocer."),
    "ask_language": ("Nice to meet you, {name}. Will you talk to me in English, Spanish, or both?",
                     "Mucho gusto, {name}. ¿Me vas a hablar en inglés, en español o en los dos?"),
    "stop_keep": ("Okay, stopping. Should I keep what we've done so far?",
                  "Va, le paramos. ¿Guardo lo que llevamos?"),
    "stopped": ("Okay, I stopped. Nothing was saved.", "Va, ya paré. No guardé nada."),
    "move_last": ("Last spot. ", "Último lugar. "),
    "move_great": ("Great. ", "¡Muy bien! "),
    "move_far": ("Go to the other side of the room, where you'd usually be when you call me from "
                 "far away. Don't shout; use the voice you'd really use.",
                 "Ve al otro lado del cuarto, donde normalmente estarías cuando me hablas de lejos. "
                 "No grites; usa la voz que de veras usarías."),
    "move_mid": ("Now walk about 10 feet away, around three big steps. This helps me learn what "
                 "you sound like from farther off.",
                 "Ahora aléjate como tres metros, unos tres pasos grandes. Así aprendo cómo suenas "
                 "de más lejos."),
    "move_near": ("Now come back close, about an arm's length from the mic.",
                  "Ahora regresa cerquita, como a un brazo de distancia del micrófono."),
    "move_ready": (" Say ready when you're there.", " Di listo cuando estés ahí."),
    "wake_first": ("First, stand about an arm's length from the microphone. When you hear the "
                   "beep, say Alexa once, in your normal voice, like you're calling me. ",
                   "Primero, párate como a un brazo de distancia del micrófono. Cuando escuches el "
                   "bip, di Alexa una vez, con tu voz normal, como si me estuvieras llamando. "),
    "wake_beep": ("When you hear the beep, say Alexa. ", "Cuando escuches el bip, di Alexa. "),
    "wake_last": ("Got it. Last one here. ", "Va. La última aquí. "),
    "wake_more": ("Got it. {left} more. ", "Va. Faltan {left}. "),
    "wake_again": ("Good. Again. ", "Bien. Otra vez. "),
    "sentence": ("Now, after the beep, repeat this sentence:",
                 "Ahora, después del bip, repite esta frase:"),
    "sentence_other": ("Now, after the beep, repeat this sentence in Spanish:",
                       "Ahora, después del bip, repite esta frase en inglés:"),
    "missed": ("I didn't catch that one. ", "Esa no la alcancé a oír. "),
    "someone_else": ("That sounded like someone else. ", "Esa sonó como otra persona. "),
    "skip": ("Let's skip that one. ", "Mejor nos saltamos esa. "),
    "retry": ("Let's try again. ", "Vamos otra vez. "),
    "resume": ("Okay, let's pick up where we left off. ", "Va, seguimos donde nos quedamos. "),
    "no_clips": ("I didn't get any recordings, so nothing changed. You can try again any time.",
                 "No me llegó ninguna grabación, así que no cambió nada. Puedes intentar cuando "
                 "quieras."),
    "enough": ("That's enough for now, {name}. ", "Con eso basta por ahora, {name}. "),
    "all_done": ("All done, {name}! ", "¡Listo, {name}! "),
    "know_now": ("I can recognize your voice now. ", "Ya puedo reconocer tu voz. "),
    "updated": ("Your voice profile is updated. ", "Ya actualicé tu perfil de voz. "),
    "heard": ("I heard the wake word ", "Escuché la palabra de activación "),
    "heard_part": ("{h} of {n} {where}", "{h} de {n} {where}"),
    "and": (", and ", " y "),
    "louder": ("{where}, speak a little louder. ", "{where}, habla un poquito más fuerte. "),
    "to_check": ("To check, say: Alexa, who am I?", "Para comprobarlo, di: Alexa, ¿quién soy?"),
    "to_improve": (" To improve it later, say: Alexa, improve voice recognition.",
                   " Para mejorarlo después, di: Alexa, mejora el reconocimiento de voz."),
    "near": ("up close", "de cerca"),
    "mid": ("from 10 feet", "a tres metros"),
    "mid_short": ("from 10 feet away", "a tres metros"),
    "far": ("from across the room", "desde el otro lado del cuarto"),
}
LANG_NAMES = {"en": {"en": "English", "es": "Spanish", "both": "English and Spanish"},
              "es": {"en": "Inglés", "es": "Español", "both": "Inglés y español"}}

# The display card, same idea.
CARD = {
    "spot_near": ("Arm's length", "A un brazo"),
    "spot_mid": ("10 feet away", "A tres metros"),
    "spot_far": ("Across the room", "Al otro lado"),
    "hint_near": ("About an arm's length from the mic", "Como a un brazo del micrófono"),
    "hint_mid": ("About three big steps back", "Unos tres pasos grandes atrás"),
    "hint_far": ("Where you'd usually call from", "Desde donde sueles hablarme"),
    "wake_sub": ("Say it once after the beep, in your normal voice.",
                 "Dilo una vez después del bip, con tu voz normal."),
    "sentence_sub": ("Repeat this after the beep.", "Repite esto después del bip."),
    "move_sub": ('{hint}. Say "ready" when you\'re there.', '{hint}. Di "listo" cuando estés ahí.'),
    "done": ("Done", "Listo"),
    "done_sub": ("Antigua knows your voice now.", "Antigua ya conoce tu voz."),
    "paused": ("Paused", "En pausa"),
    "paused_sub": ("Keep what we've done so far?", "¿Guardo lo que llevamos?"),
    "answer_sub": ("Just answer out loud.", "Nada más contesta en voz alta."),
    "q_name": ("What's your name?", "¿Cómo te llamas?"),
    "q_name_ok": ("Is it {name}?", "¿Es {name}?"),
    "q_replace_ok": ("Replace the voice saved for {name}?", "¿Cambio la voz guardada de {name}?"),
    "q_existing": ("Improve it, or start over?", "¿La mejoramos o empezamos de nuevo?"),
    "q_language": ("English, Spanish, or both?", "¿Inglés, español o los dos?"),
    "q_keep_ok": ("Is this {name}?", "¿Eres {name}?"),
}


def say(lang: str, key: str, **kw) -> str:
    en, es = SAY[key]
    return (es if lang == "es" else en).format(**kw)


def card_text(lang: str, key: str, **kw) -> str:
    en, es = CARD[key]
    return (es if lang == "es" else en).format(**kw)

# ── What people say ─────────────────────────────────────────────────────────
# Spanish requests reach here translated to English (pipeline), so the
# English patterns do most of the work; the Spanish ones catch a direct hit.

_VOICE = r"(?:my\s+voice|mi\s+voz)"
# Two skills share "my voice" (user decision 2026-12-06): "train my voice" is
# recording someone so Antigua can speak in their voice (the phone-guided
# session); "improve voice recognition" is this module's session, teaching
# speaker ID who's talking. Until the recording session exists, "train my
# voice" says so and offers recognition.
_RECOG = r"(?:(?:my|the)\s+)?voice\s+recognition"
KEEP_RE = re.compile(
    rf"\b(?:keep|continue|resume|finish)\s+(?:improving|training|setting\s+up)\s+{_RECOG}"
    rf"|\bimprove\s+{_RECOG}\s+(?:more|again|some\s+more)"
    r"|\bsigue\s+mejorando\s+(?:el|mi)\s+reconocimiento(?:\s+de\s+voz)?", re.I)
RECOG_RE = re.compile(
    rf"\b(?:improve|set\s+up|start|do|train|fix)\s+{_RECOG}"
    r"|\b(?:learn|teach\s+you)\s+(?:how\s+)?to\s+recognize\s+(?:me|my\s+voice)"
    r"|\brecognize\s+my\s+voice\s+better"
    r"|\bmejora(?:r)?\s+(?:el|mi)\s+reconocimiento(?:\s+de\s+voz)?"
    r"|\baprende\s+a\s+reconocer(?:me|\s+mi\s+voz)", re.I)
CLONE_RE = re.compile(
    rf"\b(?:train|record|set\s+up|clone|copy)\s+{_VOICE}"
    rf"|\bmake\s+(?:a\s+)?(?:copy\s+of\s+)?{_VOICE}"
    r"|\b(?:start|do)\s+(?:the\s+)?voice\s+training\b"
    r"|\b(?:entr[eé]na(?:r|me)?|graba(?:r|me)?|clona(?:r)?|copia(?:r)?)\s+mi\s+voz", re.I)
RENAME_RE = re.compile(
    rf"\b(?:change|rename|fix)\s+(?:the\s+)?(?:name\s+(?:of|on|for)\s+)?{_VOICE}(?:'?s)?(?:\s+name)?"
    rf"|\bcall\s+{_VOICE}\b|\bchange\s+(?:the\s+)?name\s+(?:on|of)\s+my\s+voice"
    r"|\bcambia\s+el\s+nombre\s+de\s+mi\s+voz", re.I)
RENAME_TO_RE = re.compile(r"\b(?:to|as|a)\s+(?P<name>[A-Za-zÀ-ÿ' -]{2,40})\s*[.!?]*$", re.I)
REMOVE_RE = re.compile(
    rf"\b(?:remove|delete|forget|erase|clear)\s+(?:{_VOICE}|(?P<who>[A-Za-zÀ-ÿ' ]{{2,30}}?)'s\s+voice)"
    r"(?:\s+(?:training|profile))?\b|\b(?:b[oó]rra(?:r|me)?|olv[ií]da(?:te\s+de)?|elimina)\s+mi\s+voz", re.I)
WHO_RE = re.compile(
    r"^\s*[¿¡]?(?:hey\s+|so\s+|okay\s+|ok\s+)?(?:who\s+am\s+i"
    r"|do\s+you\s+(?:know|recognize)\s+(?:my\s+voice|who\s+i\s+am|me)"
    r"|whose\s+voice\s+is\s+this|can\s+you\s+tell\s+who\s+(?:i\s+am|this\s+is)"
    r"|(?:sabes\s+)?qui[eé]n\s+soy)\s*[?.!]*\s*$", re.I)
LIST_RE = re.compile(
    r"\bwhose\s+voices?\s+(?:do\s+you\s+know|have\s+you\s+learned|can\s+you\s+recognize)"
    r"|\bwho\s+(?:all\s+)?(?:do|can)\s+you\s+recognize\b"
    r"|\b(?:list|what\s+are)\s+(?:the\s+)?voice\s+profiles\b", re.I)
STOP_RE = re.compile(
    r"^\s*(?:stop|cancel|quit|never\s*mind|forget\s+it|that's\s+enough|end\s+(?:it|training)"
    r"|stop\s+training|para(?:le)?|det[eé]nte|alto|basta|c[aá]ncela(?:lo)?|ya\s+no)\b", re.I)
YES_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|yah|sure|correct|right|that's\s+(?:right|correct|it)|exactly"
    r"|ok(?:ay)?|s[ií]|claro|[eé]so|go\s+ahead|do\s+it|please|affirmative|uh[- ]huh"
    r"|[oó]rale|sale|va|[aá]ndale|aj[aá]|correcto|as[ií]\s+es|est[aá]\s+bien)\b", re.I)
NO_RE = re.compile(
    r"^\s*(?:no|nope|nah|wrong|not\s+(?:quite|right|really)|that's\s+(?:wrong|not\s+(?:it|right))"
    r"|incorrect|negative|nel|para\s+nada)\b", re.I)
READY_RE = re.compile(
    r"\b(?:ready|i'?m\s+(?:here|there|set)|here|there|ok(?:ay)?|go|let'?s\s+go|set|done"
    r"|listo|lista|ya|vamos|aqu[ií]|sale|va|ll?egu[eé])\b", re.I)
IMPROVE_RE = re.compile(r"\b(?:improve|better|keep|add|more|continue|mejor\w*|sigue|seguir|m[aá]s)\b", re.I)
OVER_RE = re.compile(r"\b(?:start\s+over|over|fresh|again|new|replace|redo|from\s+scratch"
                     r"|de\s+nuevo|desde\s+cero|otra\s+vez|empeza\w*|borr\w+\s+y)\b", re.I)
_NAME_LEAD = re.compile(
    r"^\s*(?:(?:hi|hey|hello|um+|uh+|so|well|oh|okay)[, ]+)*"
    r"(?:my\s+name\s+is|my\s+name's|i'?m|i\s+am|it'?s|it\s+is|this\s+is|call\s+me|name'?s"
    r"|me\s+llamo|soy|mi\s+nombre\s+es)?\s*", re.I)
_NOT_NAMES = {"yes", "no", "yeah", "nope", "okay", "ok", "stop", "cancel", "ready", "what", "huh",
              "english", "spanish", "both", "alexa", "antigua", "sure", "um", "uh",
              "si", "sí", "listo", "lista", "va", "sale", "ingles", "inglés", "espanol", "español",
              "ambos", "para", "ya"}


def parse_name(text: str) -> str | None:
    """'my name is alex' -> 'Alex'. One to three words, or None."""
    t = _NAME_LEAD.sub("", text or "", count=1)
    t = re.sub(r"[^A-Za-zÀ-ÿ' -]", " ", t)
    words = [w.strip("'-") for w in t.split() if w.strip("'-")]
    if not words or len(words) > 3 or words[0].lower() in _NOT_NAMES:
        return None
    return " ".join(w[:1].upper() + w[1:] for w in words)


def parse_language(text: str) -> str | None:
    t = (text or "").lower()
    en = bool(re.search(r"\b(?:english|ingl[eé]s)\b", t))
    es = bool(re.search(r"\b(?:spanish|espa[nñ]ol|castellano)\b", t))
    if re.search(r"\b(?:both|bilingual|biling[uü]e|ambos|los\s+dos|either|mix)\b", t) or (en and es):
        return "both"
    return "es" if es else "en" if en else None


def possessive(name: str) -> str:
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def _norm(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _mean(vs: list[list[float]]) -> list[float]:
    vs = [_norm(v) for v in vs]
    return _norm([sum(col) / len(vs) for col in zip(*vs)])


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(_norm(a), _norm(b)))


# ── A session ───────────────────────────────────────────────────────────────

@dataclass
class Step:
    kind: str                 # "wake" | "sentence" | "move"
    spot: int
    text: str = ""            # the sentence to repeat
    lang: str = "en"          # its language
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:6])


@dataclass
class Clip:
    path: str
    embedding: list[float]
    kind: str
    spot: int
    woke: bool | None = None


@dataclass
class Session:
    conv: str
    stage: str                # see Trainer.text_turn
    mode: str = "new"         # "new" | "more"
    name: str = ""
    member: str | None = None
    language: str = "en"
    talk: str = "en"          # the language Antigua speaks to them in
    replace: str | None = None    # an existing profile this one replaces
    plan: list[Step] = field(default_factory=list)
    pos: int = 0
    retries: int = 0
    clips: list[Clip] = field(default_factory=list)
    wake: dict = field(default_factory=dict)      # spot id -> [heard, tried]
    rename_to: str = ""
    updated: float = field(default_factory=time.time)

    @property
    def step(self) -> Step | None:
        return self.plan[self.pos] if 0 <= self.pos < len(self.plan) else None


@dataclass
class Reply:
    """What the pipeline says and does next. `capture` asks the bridge to
    record right after this reply's audio (it ends with countdown + beep);
    `prompt_lang` + `prompt` are a sentence to say in its own voice before
    the countdown."""
    say: str
    capture: dict | None = None
    prompt: str = ""
    prompt_lang: str = "en"
    expects: bool = False
    window_s: float | None = None
    end: bool = False
    card: dict | None = None
    clear_card: bool = False
    lang: str = "en"          # the language `say` is in (set by Trainer per turn)


class Trainer:
    """One training session at a time (one kitchen). Pending stages:
    name, name_ok, replace_ok, existing, language, ready, capture, stop_keep,
    keep_ok, keep_name, rename_new, rename_ok, remove_ok."""

    def __init__(self, profiles, analyze: Callable[[str], dict], data_dir: Path,
                 household_member: Callable[[str], str | None] = lambda n: None,
                 clock: Callable[[], float] = time.time,
                 cloned: Callable[[str], bool] = lambda n: False,
                 forget_clone: Callable[[str], None] = lambda n: None,
                 record: Callable[[str, str | None], str] | None = None):
        self.profiles = profiles
        # A voice pack made from this person's voice (voices.py): "remove my voice"
        # deletes it too, as its consent line promises.
        self.cloned, self.forget_clone = cloned, forget_clone
        # "Train my voice": voice_record.Recorder.begin(lang, speaker) -> what to say.
        self.record = record
        self.analyze = analyze
        self.dir = Path(data_dir) / "voice_profiles"
        self.member_of = household_member
        self.clock = clock
        self._s: Session | None = None
        self._talk = "en"         # this turn's language, for say()
        self._lock = Lock()

    # Entry points ──────────────────────────────────────────────────────────

    def active(self, conv: str = "") -> Session | None:
        s = self._s
        if s and self.clock() - s.updated > SESSION_TTL_S:
            log.info("Voice training: session for %s timed out", s.name or "?")
            self._discard(s)
            self._s = s = None
        return s if s and (not conv or s.conv == conv) else None

    def _resumable(self, text: str) -> Session | None:
        """A session left waiting at a spot (the listening window ran out)
        picks up on "keep improving voice recognition", or a bare "ready"."""
        s = self.active()
        if s is None or s.stage not in ("ready", "capture"):
            return None
        if KEEP_RE.search(text) or (READY_RE.search(text) and len(text.split()) <= 4):
            return s
        return None

    def handles(self, text: str, conv: str) -> bool:
        """Whether a turn belongs here: the session's own conversation, or
        one of the voice commands."""
        if self.active(conv) or self._resumable(text or ""):
            return True
        return bool(text) and any(r.search(text) for r in
                                  (KEEP_RE, RECOG_RE, CLONE_RE, RENAME_RE, REMOVE_RE, WHO_RE, LIST_RE))

    def text_turn(self, text: str, conv: str, speaker: str | None, lang: str = "en") -> Reply | None:
        """`lang` is the turn's language ("es": a Spanish request). A new
        session talks in it; a running one keeps its own."""
        with self._lock:
            s = self.active(conv)
            if s is None:
                paused = self._resumable(text or "")
                if paused is not None:
                    paused.conv, paused.updated = conv, self.clock()
                    self._talk = paused.talk
                    if paused.stage == "ready":     # they're at the spot already
                        paused.pos += 1
                    return self._out(self._prompt(paused, lead=self._say("resume")))
                self._talk = "es" if lang == "es" else "en"
                return self._out(self._command(text or "", conv, speaker))
            s.updated = self.clock()
            self._talk = s.talk
            return self._out(self._answer(s, (text or "").strip(), speaker))

    def capture_turn(self, conv: str, step_id: str, wav: str, woke: bool | None) -> Reply:
        with self._lock:
            s = self.active()
            if s is None or s.stage != "capture" or s.step is None or s.step.id != step_id:
                log.info("Voice training: stray capture %s ignored", step_id)
                return Reply("", end=True)
            s.conv, s.updated = conv or s.conv, self.clock()
            self._talk = s.talk
            return self._out(self._took(s, wav, woke))

    def _out(self, r: Reply | None) -> Reply | None:
        if r is not None:
            r.lang = self._talk
        return r

    def _say(self, key: str, **kw) -> str:
        return say(self._talk, key, **kw)

    def _new(self, **kw) -> Session:
        """A fresh session, talking in this turn's language."""
        self._s = s = Session(talk=self._talk, **kw)
        return s

    # Commands with no session ─────────────────────────────────────────────

    def _command(self, text: str, conv: str, speaker: str | None) -> Reply | None:
        if KEEP_RE.search(text):
            return self._keep(conv, speaker)
        if REMOVE_RE.search(text):
            return self._remove(conv, speaker, REMOVE_RE.search(text).group("who"))
        if RENAME_RE.search(text):
            m = RENAME_TO_RE.search(text)
            return self._rename(conv, speaker, parse_name(m.group("name")) if m else None)
        if RECOG_RE.search(text):
            return self._train(conv, speaker)
        if CLONE_RE.search(text):
            if self.record is not None:
                return Reply(self.record(self._talk, speaker), end=True)
            self._new(conv=conv, stage="clone_offer")     # no card: nothing starts yet
            return Reply(self._say("clone_offer"), expects=True, window_s=ANSWER_WINDOW_S)
        if WHO_RE.search(text):
            if speaker:
                return Reply(self._say("who_yes", name=speaker))
            return Reply(self._say("who_unsure"))
        if LIST_RE.search(text):
            names = sorted(self.profiles.enrolled_people())
            if not names:
                return Reply(self._say("list_none"))
            last = " y " if self._talk == "es" else " and "
            listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + last + names[-1]
            return Reply(self._say("list_one" if len(names) == 1 else "list_many",
                                   n=len(names), listed=listed))
        return None

    def _train(self, conv, speaker) -> Reply:
        s = self._new(conv=conv, stage="name")
        if speaker and self.profiles.person(speaker) is not None:
            s.name, s.stage = speaker, "existing"
            return self._ask(s, self._say("already", name=speaker))
        return self._ask(s, self._say("intro"))

    def _keep(self, conv, speaker) -> Reply:
        if speaker and self.profiles.person(speaker) is not None:
            s = self._new(conv=conv, stage="keep_ok", mode="more", name=speaker)
            return self._ask(s, self._say("keep_ok", name=speaker))
        s = self._new(conv=conv, stage="keep_name", mode="more")
        return self._ask(s, self._say("keep_who"))

    def _rename(self, conv, speaker, new) -> Reply:
        if not speaker:
            return Reply(self._say("rename_nobody"))
        s = self._new(conv=conv, stage="rename_new", name=speaker)
        if new and new != speaker:
            s.rename_to, s.stage = new, "rename_ok"
            return self._ask(s, self._say("rename_check", new=new, old=speaker))
        return self._ask(s, self._say("rename_ask", name=speaker))

    def _remove(self, conv, speaker, who) -> Reply:
        target = self.profiles.find(who) if who else speaker
        if who and not target:
            return Reply(self._say("remove_none", who=who.strip()))
        if not speaker:
            return Reply(self._say("remove_nobody"))
        if target != speaker:
            return Reply(self._say("remove_other", target=target))
        s = self._new(conv=conv, stage="remove_ok", name=speaker)
        key = "remove_check_clone" if self.cloned(speaker) else "remove_check"
        return self._ask(s, self._say(key, poss=possessive(speaker), name=speaker))

    # Answers inside a session ─────────────────────────────────────────────

    def _answer(self, s: Session, text: str, speaker: str | None) -> Reply:
        if STOP_RE.search(text) and s.stage not in ("stop_keep",):
            return self._stop(s)
        st = s.stage
        yes, no = bool(YES_RE.search(text)), bool(NO_RE.search(text))

        if st == "clone_offer":
            if yes:
                self._s = None
                return self._train(s.conv, speaker)
            self._s = None
            return Reply(self._say("clone_no"), end=True, clear_card=True)
        if st == "name":
            name = parse_name(text)
            if not name:
                return self._ask(s, self._say("name_again"))
            s.name, s.stage = name, "name_ok"
            return self._ask(s, self._say("name_check", name=name))
        if st == "name_ok":
            if no:
                s.stage = "name"
                return self._ask(s, self._say("name_retry"))
            if not yes:
                return self._ask(s, self._say("name_yesno", name=s.name))
            existing = self.profiles.find(s.name)
            if existing:
                s.name = existing
                if speaker == existing:
                    s.stage = "existing"
                    return self._ask(s, self._say("already", name=existing))
                s.stage = "replace_ok"
                return self._ask(s, self._say("replace_q", name=existing))
            return self._ask_language(s)
        if st == "replace_ok":
            if no:
                s.stage, s.name = "name", ""
                return self._ask(s, self._say("replace_no"))
            if not yes:
                return self._ask(s, self._say("replace_yesno", name=s.name))
            s.replace = s.name
            return self._ask_language(s)
        if st == "existing":
            if OVER_RE.search(text):
                s.replace = s.name
                return self._ask_language(s)
            if IMPROVE_RE.search(text) or yes:
                s.mode = "more"
                return self._begin(s)
            return self._ask(s, self._say("existing_choose"))
        if st == "language":
            lang = parse_language(text)
            if not lang:
                return self._ask(s, self._say("language_again"))
            s.language = lang
            if lang in ("en", "es"):
                # Only one language: the instructions follow it too.
                s.talk = self._talk = lang
            return self._begin(s, lead=self._say("language_got", which=LANG_NAMES[self._talk][lang]))
        if st == "ready":
            if READY_RE.search(text) or yes:
                s.pos += 1
                return self._prompt(s)
            return self._ask(s, self._say("ready_again"), window=READY_WINDOW_S)
        if st == "capture":
            # Speech in place of a recording (the bridge didn't capture): go again.
            return self._prompt(s, lead=self._say("again_that"))
        if st == "stop_keep":
            if yes:
                return self._finish(s, partial=True)
            self._discard(s)
            return Reply(self._say("nothing_saved"), end=True, clear_card=True)
        if st == "keep_ok":
            if no:
                s.stage = "keep_name"
                return self._ask(s, self._say("keep_name_q"))
            if not yes:
                return self._ask(s, self._say("keep_yesno", name=s.name))
            return self._begin(s)
        if st == "keep_name":
            name = parse_name(text)
            found = self.profiles.find(name) if name else None
            if not found:
                self._s = None
                return Reply(self._say("keep_unknown", name=name or self._say("that_name")), end=True)
            s.name = found
            return self._begin(s)
        if st == "rename_new":
            new = parse_name(text)
            if not new:
                return self._ask(s, self._say("rename_new_q"))
            s.rename_to, s.stage = new, "rename_ok"
            return self._ask(s, self._say("rename_check", new=new, old=s.name))
        if st == "rename_ok":
            if no:
                s.stage = "rename_new"
                return self._ask(s, self._say("rename_retry"))
            if not yes:
                return self._ask(s, self._say("rename_yesno", new=s.rename_to))
            self._s = None
            if self.profiles.find(s.rename_to) and self.profiles.find(s.rename_to) != s.name:
                return Reply(self._say("rename_taken", new=s.rename_to, old=s.name), end=True)
            self.profiles.rename(s.name, s.rename_to)
            return Reply(self._say("rename_done", new=s.rename_to), end=True)
        if st == "remove_ok":
            self._s = None
            if not yes:
                return Reply(self._say("remove_kept"), end=True)
            cloned = self.cloned(s.name)
            details = self.profiles.remove(s.name) or {}
            if details.get("id"):
                shutil.rmtree(self.dir / details["id"], ignore_errors=True)
            if cloned:
                self.forget_clone(s.name)
                return Reply(self._say("remove_done_clone", poss=possessive(s.name), name=s.name),
                             end=True)
            return Reply(self._say("remove_done", poss=possessive(s.name), name=s.name), end=True)
        self._s = None
        return Reply("", end=True)

    def _ask_language(self, s: Session) -> Reply:
        s.stage = "language"
        return self._ask(s, self._say("ask_language", name=s.name))

    def _stop(self, s: Session) -> Reply:
        done_first = sum(1 for c in s.clips if c.spot == 0) >= WAKES_PER_SPOT
        if s.stage in ("capture", "ready") and done_first:
            s.stage = "stop_keep"
            return self._ask(s, self._say("stop_keep"), card=self._card(s, "stopped"))
        self._discard(s)
        return Reply(self._say("stopped"), end=True, clear_card=True)

    # The recordings ───────────────────────────────────────────────────────

    def _begin(self, s: Session, lead: str = "") -> Reply:
        s.plan, s.pos, s.retries = self._plan(s), 0, 0
        s.wake = {sp["id"]: [0, 0] for sp in SPOTS}
        return self._prompt(s, lead=lead, first=True)

    def _plan(self, s: Session) -> list[Step]:
        order = [0, 1, 2]
        if s.mode == "more":
            # Weakest spot first: where the wake word was heard least.
            wake = (self.profiles.person(s.name) or {}).get("wake", {})
            def score(i):
                h, n = wake.get(SPOTS[i]["id"], [0, 0])
                return h / n if n else 0.0
            order = sorted(order, key=score)
        wakes = MORE_WAKES_PER_SPOT if s.mode == "more" else WAKES_PER_SPOT
        langs = {"en": ["en"], "es": ["es"], "both": ["en", "es"]}[s.language]
        n_sent = 0
        plan: list[Step] = []
        for k, spot in enumerate(order):
            if k or spot != 0:
                plan.append(Step("move", spot))
            plan += [Step("wake", spot) for _ in range(wakes)]
            for _ in range(1 if s.mode == "more" and k else
                           (1 if s.mode == "more" else SENTENCES_PER_SPOT[spot])):
                lang = langs[n_sent % len(langs)]
                text = SENTENCES[lang][n_sent % len(SENTENCES[lang])]
                plan.append(Step("sentence", spot, text, lang))
                n_sent += 1
        return plan

    def _prompt(self, s: Session, lead: str = "", first: bool = False) -> Reply:
        """Ask for the step at s.pos."""
        st = s.step
        if st is None:
            return self._finish(s)
        if st.kind == "move":
            s.stage = "ready"
            far = st.spot == 2
            last = not any(p.kind == "move" for p in s.plan[s.pos + 1:])
            text = (lead + ("" if first else self._say("move_last") if last else self._say("move_great"))
                    + self._say("move_far" if far else "move_mid" if st.spot == 1 else "move_near")
                    + self._say("move_ready"))
            return self._ask(s, text, window=READY_WINDOW_S, card=self._card(s, "move"))
        s.stage = "capture"
        if st.kind == "wake":
            n = sum(1 for p in s.plan[:s.pos] if p.kind == "wake" and p.spot == st.spot)
            if first and st.spot == 0:
                text = lead + self._say("wake_first")
            elif n == 0:
                text = lead + self._say("wake_beep")
            else:
                total = sum(1 for p in s.plan if p.kind == "wake" and p.spot == st.spot)
                left = total - n
                text = lead + (self._say("wake_last") if left == 1 else
                               self._say("wake_more", left=left) if n == 1 else self._say("wake_again"))
            return Reply(text + COUNTDOWNS[self._talk], capture=self._cap(st, WAKE_SECONDS),
                         card=self._card(s, "wake"), window_s=None)
        text = lead + self._say("sentence" if st.lang == self._talk else "sentence_other")
        return Reply(text, prompt=st.text, prompt_lang=st.lang,
                     capture=self._cap(st, SENTENCE_SECONDS), card=self._card(s, "sentence"))

    @staticmethod
    def _cap(st: Step, seconds: float) -> dict:
        return {"step": st.id, "kind": st.kind, "seconds": seconds}

    def _took(self, s: Session, wav: str, woke: bool | None) -> Reply:
        st = s.step
        info = {}
        try:
            info = self.analyze(wav) or {}
        except Exception:  # noqa: BLE001 — a bad clip is a retry, never a crash
            log.warning("Voice training: clip analysis failed", exc_info=True)
        emb, speech = info.get("embedding"), float(info.get("speech_s") or 0.0)
        log.info("Voice training: %s %s spot=%s speech=%.2fs woke=%s", s.name, st.kind,
                 SPOTS[st.spot]["id"], speech, woke)
        if speech < MIN_SPEECH_S or not emb:
            return self._retry(s, self._say("missed"))
        if len(s.clips) >= 3:
            # Single clips of the same person score as low as ~0.1 against
            # their own mean (this week's kitchen clips), so a low score alone
            # isn't proof: it must also be a confident match for someone else.
            sim = _cos(emb, _mean([c.embedding for c in s.clips]))
            other = self.profiles.identify(emb) if sim < OTHER_VOICE_SIM else None
            if other and other[0] not in (s.name, s.replace):
                log.info("Voice training: clip sounds like %s (%.2f to session)", other[0], sim)
                return self._retry(s, self._say("someone_else"))
        s.clips.append(Clip(self._keep_clip(s, wav), emb, st.kind, st.spot, woke))
        if st.kind == "wake" and woke is not None:
            tally = s.wake[SPOTS[st.spot]["id"]]
            tally[1] += 1
            tally[0] += 1 if woke else 0
        s.pos, s.retries = s.pos + 1, 0
        return self._prompt(s)

    def _retry(self, s: Session, why: str) -> Reply:
        s.retries += 1
        if s.retries > MAX_RETRIES:
            s.pos, s.retries = s.pos + 1, 0
            return self._prompt(s, lead=why + self._say("skip"))
        return self._prompt(s, lead=why + self._say("retry"))

    def _keep_clip(self, s: Session, wav: str) -> str:
        tmp = self.dir / "_session"
        tmp.mkdir(parents=True, exist_ok=True)
        dst = tmp / f"{len(s.clips):02d}_{uuid.uuid4().hex[:6]}.wav"
        try:
            shutil.copyfile(wav, dst)
        except OSError:
            return ""
        return str(dst)

    def _finish(self, s: Session, partial: bool = False) -> Reply:
        self._s = None
        if not s.clips:
            self._discard(s)
            return Reply(self._say("no_clips"), end=True, clear_card=True)
        old = self.profiles.person(s.name) if s.mode == "more" else None
        pid = (old or {}).get("id") or uuid.uuid4().hex[:10]
        folder = self.dir / pid
        if s.mode != "more":
            for prev in {s.replace, s.name} - {None}:
                prev_id = (self.profiles.person(prev) or {}).get("id")
                if prev_id:
                    shutil.rmtree(self.dir / prev_id, ignore_errors=True)
        folder.mkdir(parents=True, exist_ok=True)
        stored = self._stored(folder) if s.mode == "more" else []
        new = []
        for c in s.clips:
            name = f"{int(self.clock())}_{len(stored) + len(new):03d}_{c.kind}_{SPOTS[c.spot]['id']}.wav"
            if c.path:
                try:
                    shutil.move(c.path, folder / name)
                except OSError:
                    name = ""
            new.append({"file": name, "kind": c.kind, "spot": SPOTS[c.spot]["id"],
                        "embedding": c.embedding, "guided": True})
        keep = (stored + new)[-MAX_CLIPS:]
        for gone in (stored + new)[:-MAX_CLIPS]:
            if gone.get("file"):
                (folder / gone["file"]).unlink(missing_ok=True)
        (folder / "embeddings.json").write_text(json.dumps(keep))
        wake = dict((old or {}).get("wake", {}))
        for spot, (h, n) in s.wake.items():
            if n:
                ph, pn = wake.get(spot, [0, 0])
                wake[spot] = [ph + h, pn + n] if s.mode == "more" else [h, n]
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        details = {
            "id": pid,
            "member": s.member if s.member is not None else (old or {}).get("member") or self.member_of(s.name),
            "language": s.language if s.mode != "more" else (old or {}).get("language", s.language),
            "created": (old or {}).get("created", now), "updated": now,
            "clips": len(keep), "guided_clips": sum(1 for k in keep if k.get("guided")),
            "wake": wake,
        }
        if s.replace and s.replace != s.name:
            self.profiles.remove(s.replace)
        self.profiles.save_person(s.name, _mean([k["embedding"] for k in keep]), details)
        self._discard(s)
        heard = [(SPOTS[i], s.wake[SPOTS[i]["id"]]) for i in range(3) if s.wake[SPOTS[i]["id"]][1]]
        text = self._say("enough" if partial else "all_done", name=s.name)
        text += self._say("know_now" if s.mode != "more" else "updated")
        if heard:
            parts = [self._say("heard_part", h=h, n=n, where=self._where(sp["id"])) for sp, (h, n) in heard]
            text += self._say("heard") + (", ".join(parts[:-1]) + self._say("and") + parts[-1]
                                          if len(parts) > 1 else parts[0]) + ". "
            weak = [sp for sp, (h, n) in heard if n and h / n < 0.67]
            if weak:
                where = self._where(weak[-1]["id"], short=True)
                text += self._say("louder", where=where[:1].upper() + where[1:])
        text += self._say("to_check")
        if s.mode != "more":
            text += self._say("to_improve")
        return Reply(text, end=True, card=self._card(s, "done"))

    def _where(self, spot: str, short: bool = False) -> str:
        return self._say("mid_short" if spot == "mid" and short else spot)

    def _stored(self, folder: Path) -> list[dict]:
        try:
            return json.loads((folder / "embeddings.json").read_text())
        except (OSError, ValueError):
            return []

    def _discard(self, s: Session) -> None:
        if self._s is s:
            self._s = None
        for c in s.clips:
            if c.path:
                Path(c.path).unlink(missing_ok=True)
        s.clips = []

    # Replies and the display card ────────────────────────────────────────

    def _ask(self, s: Session, say: str, window: float = ANSWER_WINDOW_S, card: dict | None = None) -> Reply:
        return Reply(say, expects=True, window_s=window, card=card or self._card(s, "setup"))

    def _card(self, s: Session, stage: str) -> dict:
        st = s.step
        spots = []
        for i, sp in enumerate(SPOTS):
            steps = [p for p in s.plan if p.spot == i and p.kind in ("wake", "sentence")]
            got = sum(1 for c in s.clips if c.spot == i)
            state = ("done" if steps and got >= len(steps) else
                     "now" if st and st.spot == i else "next")
            spots.append({"label": card_text(s.talk, "spot_" + sp["id"]),
                          "hint": card_text(s.talk, "hint_" + sp["id"]), "total": len(steps),
                          "wakes": sum(1 for p in steps if p.kind == "wake"),
                          "done": min(got, len(steps)), "state": state})
        step = {"id": st.id if st else "", "stage": stage, "spot": st.spot if st else 0,
                "spots": spots, "prompt": "", "sub": ""}
        L = s.talk
        if stage == "wake":
            step.update(prompt="Alexa", sub=card_text(L, "wake_sub"))
        elif stage == "sentence":
            step.update(prompt=st.text, sub=card_text(L, "sentence_sub"))
        elif stage == "move":
            sid = SPOTS[st.spot]["id"]
            step.update(prompt=card_text(L, "spot_" + sid),
                        sub=card_text(L, "move_sub", hint=card_text(L, "hint_" + sid)))
        elif stage == "done":
            step.update(prompt=card_text(L, "done"), sub=card_text(L, "done_sub"),
                        result=[{"label": card_text(L, "spot_" + sp["id"]), "heard": s.wake[sp["id"]][0],
                                 "tried": s.wake[sp["id"]][1]} for sp in SPOTS if s.wake.get(sp["id"])])
        elif stage == "stopped":
            step.update(prompt=card_text(L, "paused"), sub=card_text(L, "paused_sub"))
        else:
            key = {"name": "q_name", "name_ok": "q_name_ok", "replace_ok": "q_replace_ok",
                   "existing": "q_existing", "language": "q_language", "keep_ok": "q_keep_ok",
                   "keep_name": "q_name"}.get(s.stage)
            step.update(prompt=card_text(L, key, name=s.name) if key else "",
                        sub=card_text(L, "answer_sub"))
        return {"kind": "voice_training", "name": s.name, "lang": L, "step": step}
