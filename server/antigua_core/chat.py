"""Conversation mode: "let's chat" opens a back-and-forth without the wake word.

Plain-speech follow-ups are off everywhere else because without AEC on the
Pi's speakers they looped (see the kitchen bridge's FOLLOW_UP_SPEECH_TRIGGER).
Here the user opts in, and every plain-speech turn has to pass an addressee
check first: the model is asked whether what the mic heard is someone
talking to Antigua, or a TV, people talking to each other, or her own voice
echoing back. Anything that isn't ends the mode silently. The wake word still
works as it always has.

While a chat is on, replies get a short conversational stage direction and
the conversation keeps more history (settings.CHAT_MAX_HISTORY).
"""

import logging
import random
import re
import time

import requests

from . import voices

log = logging.getLogger("antigua_core")

# Whole-utterance only: "talk to me about volcanoes" is a question, not a mode.
_START_RE = re.compile(
    r"^(?:hey[, ]+)?(?:(?:let'?s|let us|can we|could we|wanna|want to|i want to|i'd like to)\s+"
    r"(?:chat|talk|have a (?:chat|conversation))|chat with me|talk with me|keep me company"
    r"|(?:start )?(?:a )?conversation mode(?: on)?|start a conversation)"
    r"(?: for a (?:bit|while|minute|little))?(?: with (?:me|you))?(?: for a (?:bit|while|minute|little))?[.!?]*$",
    re.I,
)
_END_RE = re.compile(
    r"^(?:(?:ok(?:ay)?|alright|well)[, ]+)?"
    r"(?:that'?s (?:all|it)|i'?m done|we'?re done|i'?m good|bye(?: bye)?|goodbye|good ?night"
    r"|talk (?:to you )?later|see you(?: later)?|stop chatting|end (?:the )?(?:chat|conversation)"
    r"|conversation mode off|never ?mind|gotta go|i have to go)"
    r"(?: for now)?(?:[, ]+(?:thanks|thank you)(?: antigua)?)?[.!?]*$",
    re.I,
)
_NAMED_RE = re.compile(r"\b(?:antigua|alexa)\b", re.I)
_WORD_RE = re.compile(r"[a-z']+")

_OPENERS = ["Sure, what's on your mind?", "I'm all ears.", "Okay, let's chat. What's up?",
            "Pull up a chair. What's going on?"]
_GOODBYES = ["Okay, talk later.", "Alright, I'll be here.", "Good chat. Later."]

HINT = ("You're in a relaxed back-and-forth chat. Answer like a friend talking out loud: a "
        "sentence or two, and up to four when the topic deserves the story (the why, where you "
        "heard it), no lists. Start straight in with the answer, no opener word. Now and then end "
        "with a short question back, but not every time. Don't offer help, don't make up what "
        "happened to them.")

_IDLE_TTL = 600  # a chat nobody has spoken in for this long is over
_sessions: dict[str, dict] = {}


def is_start(transcript: str) -> bool:
    return bool(_START_RE.match(transcript.strip()))


def is_end(transcript: str) -> bool:
    return bool(_END_RE.match(transcript.strip()))


def opener() -> str:
    return random.choice(voices.active().lines_or("openers", _OPENERS))


def goodbye() -> str:
    return random.choice(voices.active().lines_or("goodbyes", _GOODBYES))


def hint() -> str:
    """The chat-mode turn hint: the active voice's, or HINT."""
    return voices.active().style_or("chat_hint", HINT)


def _cleanup():
    now = time.time()
    for cid in [c for c, s in _sessions.items() if now - s["last"] > _IDLE_TTL]:
        del _sessions[cid]


def active(conversation_id: str) -> bool:
    _cleanup()
    return conversation_id in _sessions


def begin(conversation_id: str):
    _sessions[conversation_id] = {"last": time.time(), "reply": "", "asked": False}
    log.info("Chat mode ON for conv %s", conversation_id)


def end(conversation_id: str, why: str = ""):
    if _sessions.pop(conversation_id, None) is not None:
        log.info("Chat mode OFF for conv %s%s", conversation_id, f" ({why})" if why else "")


def note_reply(conversation_id: str, reply: str, asked: bool):
    """What she just said, for the next turn's addressee check. asked = a
    skill question is waiting on the answer ("which timer?"), which is
    plainly meant for her and skips the check."""
    if s := _sessions.get(conversation_id):
        s.update(last=time.time(), reply=reply, asked=asked)


def needs_check(conversation_id: str) -> bool:
    s = _sessions.get(conversation_id)
    return bool(s) and not s["asked"]


def last_reply(conversation_id: str) -> str:
    return (_sessions.get(conversation_id) or {}).get("reply", "")


# ── Addressee check ──────────────────────────────────────────────────────────

_ADDRESSEE_PROMPT = """A voice assistant named Antigua is in a casual spoken chat with someone in a \
home kitchen. Right after Antigua spoke, its microphone picked up the speech below. Decide whether \
that speech is the person talking to Antigua (answering it, reacting, asking something, carrying on \
the chat) or something else: people talking to each other, a TV or video, song lyrics, one side of a \
phone call, or Antigua's own words echoing back.

Antigua's last line: "{last}"
Speech heard: "{heard}"

Reply with one word: YES if it is meant for Antigua, NO otherwise."""

# A fresh wake word: the detector fires on TV and on people talking to each
# other about as often as on a real "Alexa" (2026-10-15: ~30 of 75 kitchen
# turns), and the scores don't tell them apart, so the words have to.
_WAKE_PROMPT = """A voice assistant in a home kitchen heard its wake word, then recorded the speech \
below. The wake word detector often fires by mistake on a TV or on people talking to each other. \
Decide whether this speech was said to the assistant.

YES: any question someone would ask an assistant (facts, how-to, word meanings, even garbled), a \
request or command, small talk aimed at it ("how are you", "good morning", "bye"), thanks, \
reactions, emotional venting or swearing directed at it or reacting to it ("why did you do that", \
"you're dumb", "that's wrong", "what the fuck", "don't you think that's fucked up", "fuck you", \
"damn it", "bullshit"), or a question about the assistant itself ("do you like music"). A remark \
about how the assistant itself sounds, said to it, is also YES even when it names someone else \
("you sound just like him", "is that really your voice"): that person is who it's being compared \
to, not a third-party conversation. Also YES \
for anything that answers or follows up the assistant's last line below, however short.
NO: a fragment of people talking to each other about outside third-party matters (mentions of \
he/she/they or stories only they would know), a line from a TV show or video, song lyrics, or one \
side of a phone call.

Examples: "tell me a joke" YES. "how are you doing" YES. "why did you say that" YES. \
"don't you think that's fucked up" YES. "what the fuck" YES. "fuck you" YES. \
"you sound just like him" YES. "she said no" NO. "I was joking, but do you find it interesting?" NO. \
"it's dangerous" NO.

The assistant's last line: "{last}"
Speech heard: "{heard}"

Reply with one word: YES or NO."""

# Shadow follow-ups (2026-11-27): speech heard in a wake-word-only follow-up
# window, judged and logged but never answered (see follow_up_verdict). Unlike
# _ADDRESSEE_PROMPT this isn't a chat: Antigua just answered a request, and
# most speech after that is the household carrying on with its day.
_FOLLOW_UP_PROMPT = """A voice assistant named Antigua in a home kitchen just answered someone. In \
the few seconds after, its microphone picked up the speech below, without the wake word. Decide \
whether that speech continues the exchange with Antigua: a follow-up request or question ("what \
about tomorrow", "turn it down a bit", "and the living room too"), a correction ("no, I said \
Tuesday"), or a reaction to what Antigua said ("that's wrong", "thanks"). Say NO for people \
talking to each other, a TV or video, song lyrics, one side of a phone call, or Antigua's own \
words echoing back. When unsure, say NO.

Antigua's last line: "{last}"
Speech heard: "{heard}"

Reply with one word: YES or NO."""


def follow_up_verdict(heard: str, last: str, *, ollama_host, model, timeout, keep_alive="15m",
                      num_ctx=8192) -> tuple:
    """(True/False/None, reason) for speech heard after a reply with no
    wake word. None when the model couldn't answer. Shadow mode only: the
    caller logs it, nothing acts on it."""
    if not heard.strip():
        return None, "empty"
    if last and _echo(heard, last):
        return False, "echo"
    if _NAMED_RE.search(heard):
        return True, "named"
    try:
        resp = requests.post(
            f"{ollama_host}/api/generate",
            json={
                "model": model,
                "prompt": _FOLLOW_UP_PROMPT.format(last=last or "(nothing)", heard=heard.strip()),
                "stream": False,
                "think": False,
                "options": {"temperature": 0, "num_predict": 3, "num_ctx": num_ctx},
                "keep_alive": keep_alive,
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        answer = (resp.json().get("response") or "").strip().upper()
    except Exception as e:
        log.warning("Shadow follow-up check failed: %s", e)
        return None, "error"
    if not answer:
        return None, "empty-answer"
    return answer.startswith("YES"), "llm"


# Natural follow-ups, Phase 0b (the natural follow ups design notes):
# the stricter, bilingual check, logged next to follow_up_verdict. The 12-04
# review found the old prompt said YES to most of the household talking ABOUT
# Antigua ("it told me", "it sounds monotone") and to bare fillers.
_TO_HER_PROMPT = """A voice assistant named Antigua in a home kitchen just spoke. A few seconds later \
its microphone heard the speech below, with no wake word. The family speaks English and Spanish. \
Most speech after a reply is the family talking to each other, so answer TO_HER only when the \
speech is clearly said TO the assistant:
- a new request or question for it ("turn on the outlets", "what about tomorrow", "and the living \
room too", "¿y mañana?", "súbele un poco")
- a direct answer to a question the assistant just asked ("Christmas lights", "the second one", \
"sí, ya vámonos", "no, mejor al rato", "órale")
- a correction or complaint aimed at it ("no, I said Tuesday", "you're speaking English to me", \
"¿qué?", "no te entendí")
- thanks for something it just did
Answer OTHER when:
- people talk ABOUT the assistant in the third person ("it told me", "I told it", "she does that", \
"it sounds monotone", "le dije que", "me dijo que")
- people explain, show or discuss something with each other, or talk about phones, computers, \
screens or voices
- the speech is only a filler or acknowledgement that answers nothing ("okay", "oh", "yeah", \
"wow", "ajá", "?") — unless the assistant just asked a yes/no question
- it could be a TV, video, song, or one side of a phone call
When unsure, answer OTHER.

The assistant {asked}.
Assistant's last line: "{last}"
Speech heard: "{heard}"

Reply with one word: TO_HER or OTHER."""


def to_her_verdict(heard: str, last: str, *, ollama_host, model, timeout, keep_alive="15m",
                   num_ctx=8192) -> tuple:
    """(True/False/None, reason): was speech heard after a reply, with no
    wake word, said TO Antigua? The stricter, bilingual check (shadow log
    only for now). None when the model couldn't answer."""
    heard = (heard or "").strip()
    if not heard or not re.search(r"\w", heard):
        return False, "no-words"
    if last and _echo(heard, last):
        return False, "echo"
    asked = "asked a question" if (last or "").rstrip().endswith("?") else "did not ask anything"
    try:
        resp = requests.post(
            f"{ollama_host}/api/generate",
            json={
                "model": model,
                "prompt": _TO_HER_PROMPT.format(asked=asked, last=(last or "(nothing)")[-300:],
                                                heard=heard),
                "stream": False,
                "think": False,
                "options": {"temperature": 0, "num_predict": 4, "num_ctx": num_ctx},
                "keep_alive": keep_alive,
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        answer = (resp.json().get("response") or "").strip().upper()
    except Exception as e:
        log.warning("To-her check failed: %s", e)
        return None, "error"
    if not answer:
        return None, "empty-answer"
    return answer.startswith("TO_HER") or answer.startswith("TO HER"), "llm"


_DIRECT_WAKE_REACTION_RE = re.compile(
    r"\b(?:fuck\s+(?:you|off)|bite\s+me|you'?re\s+(?:full\s+of\s+shit|a\s+piece\s+of\s+shit|dumb|stupid|an\s+idiot)"
    r"|shut\s+up|what\s+the\s+fuck|what\s+the\s+hell|holy\s+shit|damn\s+it|dammit|bullshit|fucked\s+up)\b"
    r"|^(?:fuck|shit|damn|bullshit|crap)[.!?]*$",
    re.I,
)

# Common interrogatives, polite imperatives and small-talk openers that are
# unambiguously addressed to the assistant when heard after a wake word.
# Direct rule matching skips an unnecessary 0.4s LLM roundtrip.
_DIRECT_QUESTION_RE = re.compile(
    r"^(?:(?:hey|please|so|now|ok|okay)[, ]+)?"
    r"(?:what(?:'s|\s+is|\s+are|\s+does|\s+do|\s+did|\s+time)?|who(?:'s|\s+is|\s+was)?|"
    r"where(?:'s|\s+is|\s+was|\s+are)?|why(?:'s|\s+is|\s+are|\s+do|\s+did)?|"
    r"when(?:'s|\s+is|\s+was|\s+does|\s+do)?|how(?:'s|\s+is|\s+do|\s+does|\s+can|\s+much|\s+many|\s+long|\s+far|\s+old)?|"
    r"can\s+(?:you|we|i)|could\s+(?:you|we|i)|would\s+you|will\s+you|"
    r"tell\s+me|explain|describe|define|is\s+(?:it|there|that|this)|are\s+(?:there|you|they)|"
    r"do\s+(?:you|i)|does\s+(?:it|anyone)|should\s+i|"
    r"help\s+me|give\s+me|show\s+me|find|search\s+for|look\s+up|read|translate|spell|convert|"
    r"hello|hi|good\s+(?:morning|afternoon|evening|night)|how\s+are\s+you|how'?s\s+it\s+going|thank\s+you|thanks)"
    r"\b",
    re.I,
)


def is_obviously_addressed(heard: str) -> bool:
    """Return True if heard speech is unambiguously addressed to an assistant."""
    text = heard.strip()
    return bool(_NAMED_RE.search(text) or _DIRECT_QUESTION_RE.search(text) or _DIRECT_WAKE_REACTION_RE.search(text))


def _echo(heard: str, last: str) -> bool:
    """Mostly her own last line coming back through the mic."""
    h, said = _WORD_RE.findall(heard.lower()), set(_WORD_RE.findall(last.lower()))
    return len(h) >= 3 and sum(w in said for w in h) / len(h) >= 0.7


def is_addressed(heard: str, last: str, *, ollama_host, model, timeout, keep_alive="15m",
                 num_ctx=8192, after_wake=False) -> bool:
    """In a chat it fails closed: if the model can't answer, the chat ends
    rather than risk answering the TV. After a wake word it fails open — the
    detector did hear something like her name."""
    if _NAMED_RE.search(heard):
        return True
    if after_wake and (_DIRECT_WAKE_REACTION_RE.search(heard) or _DIRECT_QUESTION_RE.search(heard.strip())):
        return True
    if last and _echo(heard, last):
        log.info("Chat addressee: echo of her last line")
        return False
    prompt = _WAKE_PROMPT if after_wake else _ADDRESSEE_PROMPT
    try:
        resp = requests.post(
            f"{ollama_host}/api/generate",
            json={
                "model": model,
                "prompt": prompt.format(last=last or "(nothing yet)", heard=heard.strip()),
                "stream": False,
                "think": False,
                # Must match the chat calls, or Ollama reloads the model.
                "options": {"temperature": 0, "num_predict": 3, "num_ctx": num_ctx},
                "keep_alive": keep_alive,
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        answer = (resp.json().get("response") or "").strip().upper()
    except Exception as e:
        if after_wake:
            log.warning("Wake addressee check failed (answering anyway): %s", e)
            return True
        log.warning("Chat addressee check failed (ending chat): %s", e)
        return False
    log.info("%s addressee: %r -> %s", "Wake" if after_wake else "Chat", heard, answer or "(empty)")
    if after_wake and not answer:
        return True
    return answer.startswith("YES")
