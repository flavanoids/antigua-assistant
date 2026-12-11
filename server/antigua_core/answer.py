"""The model's answer: the turn no skill answered outright, spoken as it streams.

In order:

1. Grounding: a follow-up about the headlines or a memory just discussed
   gets the real items as context (a turn a skill already grounded in an
   article, a recipe or a role keeps that).
2. Canned answers: come-ons are brushed off, privacy facts said as written,
   "roast me" and plain jokes come from hand-written banks.
3. The search router (a small model) decides whether a plain question
   needs a web search, or research.
4. The reply plan: the persona's stage direction, the house's true facts,
   the household's preferences, and the voice and tone to speak in.
5. Streaming: the model's sentences are checked (no prompt read-backs,
   invented facts, empty openers or anything suggestive), polished, and
   spoken as they come; the first one goes out alone for fast first audio.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import (
    chat,
    claims,
    clean,
    fillers,
    focus,
    house_now,
    household_memory,
    jokes,
    netstatus,
    persona,
    privacy,
    reply_guard,
    reply_polish,
    settings,
    speech_stream,
    sysinfo,
    turn,
    turn_timing,
    voices,
)
from .caches import pin_year
from .intents.followup import LEANS_BACK
from .intents.memory import MEMORY_FOLLOWUP_RE, extract_memory_keywords, extract_query_person
from .intents.news import is_news_followup
from .intents.search import EVENT_WHEN_RE, SEARCH_TEMPORAL_RE, needs_fresh_results
from .router import Research
from .skills import followups, memory, news, people, research, search

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

log = logging.getLogger("antigua_core")

# Routes already grounded in an article, a recipe or a role: nothing may replace it.
_GROUNDED_ROUTES = ("knowledge", "knowledge_followup", "recipe_question", "role")
_MEMORY_MAX_TOKENS = 120
_GROUNDED_TEMPERATURE = 0.1  # creativity here shows up as invented dates, not personality
# Words that ask for more but name no story ("tell me more about the
# story"): filtered out before scoring so they can't dilute or fake a match.
_NEWS_FOLLOWUP_STOPWORDS = {"tell", "more", "story", "stories", "else", "any", "the"} | {
    "detail",
    "details",
    "info",
    "information",
}
# answer_length preference -> (per-turn hint, max_tokens floor)
_LENGTH_HINTS: dict[str, tuple[str, int | None]] = {
    "short": ("Answer in one short sentence.", None),
    "long": ("A fuller answer is welcome, up to four sentences.", 160),
}
_SPLIT_MIN_CHARS = 20  # neither part shorter than this: a stub sounds clipped
_SPLIT_DELIM_RE = re.compile(r"(?:[,:;—]|\s--)\s+")
_NOT_SURE = {"en": "Hmm, I'm not quite sure about that one.", "es": "Mmm, de eso no estoy segura."}

_router_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gate")


# -- the search router ---------------------------------------------------------


def _search_subject(t: turn.Turn) -> str:
    """What "they" / "it" means for the search router: the subject in focus.

    Only when this turn leans back on it; never a private place or a memory.
    """
    f = focus.get()
    if f is None or not LEANS_BACK.search(t.transcript or ""):
        return ""
    summary: str = focus.summary(f)
    return summary


def _route_search(t: turn.Turn) -> str | None:
    """The router's query for this turn (a Research for research), or None for no search."""
    router = turn.B.route_search_with_llm
    if router is None:
        return None
    subject = _search_subject(t)
    if subject:
        log.info("Search router subject: %r", subject)
        return router(t.transcript, subject=subject)
    return router(t.transcript)


def start_search_router(t: turn.Turn) -> None:
    """Ask the search router now, while the addressee check runs, instead of after it.

    The answer is used if the turn gets to the model; a dismissed turn just
    drops it (settings.SEARCH_ROUTER_PARALLEL).

    Args:
        t: The turn.
    """
    if (
        settings.SEARCH_ROUTER_PARALLEL
        and settings.SEARCH_ENABLED
        and turn.B.route_search_with_llm is not None
    ):
        t.search_route = _router_pool.submit(_route_search, t)


def _search(t: turn.Turn) -> turn.Response | None:
    """Let the router decide on a web search (or research) for a plain question.

    Costs ~0.5 s when it runs. Returns research's reply when research took
    the turn; otherwise the turn is grounded in the results, if any.
    """
    with turn_timing.timed("search_router"):
        routed = t.search_route.result() if t.search_route is not None else _route_search(t)
    if isinstance(routed, Research):
        # "Which robot vacuum should I buy": weighed across sources, or one
        # search when research can't run right now.
        result = research.start(t, str(routed))
        if result is not None:
            return result
        routed = t.transcript
    if not routed:
        return None
    query = str(routed)
    fresh = SEARCH_TEMPORAL_RE.search(query) or EVENT_WHEN_RE.search(query)
    engines = settings.SEARCH_NEWS_ENGINES if fresh else None
    # The router is told not to invent a year (it guessed wrong ones); pin it
    # here instead, where the rule is deterministic.
    if needs_fresh_results(t.transcript) or needs_fresh_results(query):
        query = pin_year(query)
    log.info("Search router: %r -> %r", t.transcript, query)
    search.run_search(t, query, engines)
    subject = _search_subject(t)
    if subject and t.extra_context:
        # The model sees "they" in the question; say who that is.
        t.extra_context = t.grounding = f"The user is asking about {subject}.\n\n{t.extra_context}"
    return None


def _wants_search(t: turn.Turn, route: str, direction: persona.Direction | None) -> bool:
    return bool(
        route == "llm"
        and direction is None
        and settings.SEARCH_ENABLED
        and t.extra_context is None
        and turn.B.route_search_with_llm is not None
        and netstatus.online()
    )


# -- grounding -------------------------------------------------------------------


def _news_stash(t: turn.Turn) -> dict[str, Any] | None:
    """The headlines just read in this conversation, else the ones in focus (household-wide).

    A wake word may have started a new conversation since they were read.
    """
    stashed = news.last_items.get(t.conversation_id)
    if isinstance(stashed, dict) and stashed:
        return stashed
    f = focus.get("news")
    return {"items": f.data} if f else None


def _best_headline(t: turn.Turn, items: list[dict[str, Any]]) -> dict[str, Any] | None:
    keywords = [
        kw
        for kw in (extract_memory_keywords(t.transcript) or [])
        if kw.lower() not in _NEWS_FOLLOWUP_STOPWORDS
    ]
    best, best_score = None, 0
    for item in items if keywords else []:
        hay = f"{item['title']} {item['summary']}".lower()
        score = sum(1 for kw in keywords if kw.lower() in hay)
        if score > best_score:
            best, best_score = item, score
    return best


def _news_followup_context(t: turn.Turn, stashed: dict[str, Any]) -> str:
    """The headline(s) a "tell me more about X" is about, as context.

    Without them the model answered from the conversation alone, which
    invented a fake Iran/Saudi backstory and a fake funding round in testing.
    """
    items = stashed["items"]
    best = _best_headline(t, items)
    if best is not None:
        matched, header, footer = [best], "The story being followed up on:", ""
    else:
        # No headline matched what was asked: say so rather than handing back
        # every unrelated headline and trusting the model to notice.
        matched = items
        header = "None of these headlines match what was just asked about:"
        footer = (
            "\n\nNone of the above relate to the request — say plainly that "
            "the headlines just read didn't cover it. Don't guess or reach "
            "for the closest-sounding one."
        )
    lines = [header]
    for item in matched:
        src = turn.B.news_cache.SOURCE_LABELS.get(item["source"], item["source"].title())
        body = item["summary"] or "(no further detail than this headline)"
        lines.append(f"[{src}] {item['title']} — {body}")
    return "\n".join(lines) + footer


def _memories(t: turn.Turn, person: str | None, keywords: list[str] | None) -> None:
    t.extra_context = turn.B.memory_store.format_for_prompt(person, days=1, keywords=keywords)
    t.max_tokens = _MEMORY_MAX_TOKENS


def _ground(t: turn.Turn, route: str) -> None:
    """Ground a follow-up about the headlines or a memory just discussed, or a memory question."""
    if route in _GROUNDED_ROUTES:
        return
    stashed = _news_stash(t) if is_news_followup(t.transcript) else None
    if stashed is not None:
        t.extra_context = _news_followup_context(t, stashed)
        t.max_tokens = settings.NEWS_MAX_TOKENS
        log.info("News follow-up: %s", t.extra_context.splitlines()[0])
    elif MEMORY_FOLLOWUP_RE.search(t.transcript) and isinstance(
        last := memory.last_topic.get(t.conversation_id), dict
    ):
        person = extract_query_person(t.transcript) or t.speaker
        topic = last["topic"]
        _memories(t, person, extract_memory_keywords(topic) or [topic])
        log.info("Memory follow-up: person=%s topic=%s", person or "all", topic)
    elif route == "memory_query":
        # extract_query_person only matches an explicit name ("what did Sam
        # take"); a bare "what did I say" names nobody, so speaker ID is what
        # answers "I" instead of searching every person.
        person = extract_query_person(t.transcript) or t.speaker
        keywords = extract_memory_keywords(t.transcript)
        _memories(t, person, keywords)
        log.info("Memory query: person=%s keywords=%s", person or "all", keywords)


# -- canned answers ----------------------------------------------------------------


def _said(t: turn.Turn, text: str) -> turn.Response:
    """Speak a canned answer and keep it in the chat history like a model answer."""
    if turn.B.remember_exchange and t.conversation_id:
        turn.B.remember_exchange(t.conversation_id, t.transcript, text)
    return turn.speak(t, text)


def _privacy(t: turn.Turn) -> turn.Response | None:
    """Data and privacy facts, said as written: the model paraphrasing them bent them."""
    info = sysinfo.model_info()
    maker = sysinfo.MAKERS.get(info["family"], "")
    said = privacy.answer(t.transcript, model=info["name"], maker=maker, lang=t.language)
    if not said:
        return None
    log.info("Privacy answer: %s", said)
    return _said(t, said)


def _banked(t: turn.Turn, direction: persona.Direction) -> turn.Response | None:
    """A privacy fact, a roast or a joke from the hand-written banks, when one fits.

    A plain "tell me a joke" comes from the bank; the model only writes one
    for a subject the bank doesn't cover, or in Spanish, where the bank's
    wordplay wouldn't survive translation.
    """
    if direction.kind == "privacy":
        return _privacy(t)
    if t.language == "es":
        return None
    if direction.kind == "roast" and direction.subject == "me":
        line = persona.roast_line()  # a hand-written line on a true house detail
        log.info("Roast bank: %s", line)
        return _said(t, line)
    if direction.kind in ("joke", "encore"):
        joke = jokes.pick(direction.subject)
        if joke:
            log.info("Joke bank: %s", joke)
            persona.record(direction, joke)
            return _said(t, joke)
    return None


def _direct(t: turn.Turn, route: str) -> tuple[persona.Direction | None, turn.Response | None]:
    """(the persona's stage direction, a canned reply) for talk with no factual shape.

    Jokes, jabs, small talk and questions about her get a direction for how
    to play it; come-ons and bare innuendo bait never reach the model.
    """
    if route != "llm" or t.extra_context is not None or t.grounding:
        return None, None
    off = clean.brush_off(t.transcript, t.language)
    if off:
        log.info("Clean: brushed off %r", t.transcript)
        return None, turn.speak(t, off)
    direction = persona.direct(t.transcript, t.conversation_id)
    if direction is None:
        return None, None
    log.info("Persona: %s — %s", direction.kind, direction.hint)
    return direction, _banked(t, direction)


# -- the reply plan ------------------------------------------------------------------


@dataclass
class _Plan:
    """How this reply is asked for and spoken."""

    direction: persona.Direction | None
    hint: str | None
    facts: claims.Facts | None  # what she may claim about right now
    talk_turn: bool  # the short chat prompt
    talk: bool  # openers and the chat tone
    guard: set[tuple[str, ...]]
    pack: voices.VoicePack
    tone: dict[str, str] = field(default_factory=dict)


def _household_hints(t: turn.Turn, route: str, turn_hint: str | None) -> str | None:
    """The household file's say in this turn (household_memory.py), one line per hint.

    Every word is a fixed template except the notes, which are quoted as
    information, and a call-me name, which was validated when it was set.
    """
    hm = household_memory.store()
    if hm.pref("reply_language") == "es":
        t.language = "es"
    hints = [turn_hint] if turn_hint else []
    if not t.grounding:
        rules = hm.rules_hint()
        if rules:
            hints.append(rules)
        length = _LENGTH_HINTS.get(hm.pref("answer_length"))
        if length:
            hints.append(length[0])
            if length[1] and not t.max_tokens:
                t.max_tokens = length[1]
        name = hm.call_name(t.speaker)
        if name:
            hints.append(f'The speaker is {t.speaker}; they like to be called "{name}".')
    if route == "llm" and not t.grounding and t.extra_context is None:
        notes = hm.prompt_notes(t.transcript)
        if notes:
            hints.append(notes)
            log.info("Household notes: %s", notes)
    return "\n".join(hints) or None


def _guard_source(hint: str | None, *, talk_turn: bool) -> set[tuple[str, ...]]:
    """What a reply must not read back: the prompt and this turn's direction (reply_guard.py)."""
    try:
        prompt = (
            turn.B.system_prompt("chat" if talk_turn else "full") if turn.B.system_prompt else ""
        )
    except Exception:  # nothing to check against; the reply still goes out
        log.exception("reply guard: no prompt to check against")
        return set()
    return reply_guard.grams(prompt, hint)


def _plan(t: turn.Turn, route: str, direction: persona.Direction | None) -> _Plan:
    unfounded = t.extra_context is None and not t.grounding
    in_chat = chat.active(t.conversation_id)
    # Conversation mode: a short, talky reply unless something above already
    # set how to answer (a persona direction, search results, an article).
    hint = direction.hint if direction else None
    if hint is None and unfounded and in_chat:
        hint = chat.hint()
    # Small talk gets the house's true facts (house_now.py): with none, the
    # model invented them ("the heat" in December, "Morning!" after lunch).
    # A claim not in them is asked again (first sentence) or dropped (claims.py).
    snapshot = house_now.get()
    facts = None
    if snapshot is not None and unfounded:
        facts = snapshot.facts()
        hint = "\n".join(filter(None, [hint, snapshot.hint()]))
        log.info("House now: %s", " ".join(snapshot.lines()))
    # Talk with no data behind it gets the short chat prompt (prompts.py):
    # her values and personality, without the task and lookup rules.
    talk_turn = (direction is not None or in_chat) and unfounded
    guard = _guard_source(hint, talk_turn=talk_turn)
    # Talk, not a task: the pack's openers go in by code (fillers.py) and its
    # chat tone, if it has one, colours the sound.
    talk = direction.kind in ("chat", "about_her") if direction else in_chat and unfounded
    plan = _Plan(
        direction,
        _household_hints(t, route, hint),
        facts,
        talk_turn=talk_turn,
        talk=talk,
        guard=guard,
        pack=voices.active(),
    )
    if talk and "chat" in plan.pack.tone:
        plan.tone["tone"] = "chat"
    # The speaker thread can't see this turn's topic/language owner
    # (voices.speak_for_turn): name it.
    if plan.pack.id != voices.house_active().id:
        plan.tone["voice"] = plan.pack.id
    return plan


def split_first(sentence: str) -> tuple[str, str]:
    """Cut a long first sentence at the clause boundary nearest its middle.

    Off by default (settings.TTS_SPLIT_FIRST_OVER_CHARS = 0 since 2026-12-06,
    with ZONOS): a comma-cut head ended on a falling tone. The rest joins the
    tail, which is synthesized as one utterance, so only one seam is added.

    Args:
        sentence: The first sentence; cut at a comma, colon, semicolon or dash.

    Returns:
        (head, rest), or (sentence, "") when it's short or has no usable break.
    """
    limit = settings.TTS_SPLIT_FIRST_OVER_CHARS
    if not limit or len(sentence) <= limit:
        return sentence, ""
    cuts = [
        m.end()
        for m in _SPLIT_DELIM_RE.finditer(sentence)
        if _SPLIT_MIN_CHARS <= m.end() <= len(sentence) - _SPLIT_MIN_CHARS
    ]
    if not cuts:
        return sentence, ""
    cut = min(cuts, key=lambda i: abs(i - len(sentence) / 2))
    return sentence[:cut].rstrip(), sentence[cut:].strip()


# -- streaming -----------------------------------------------------------------------


class _Reply:
    """One streamed reply: asks the model, checks and polishes each sentence, speaks it.

    The first sentence goes out on its own for fast first audio; later ones
    are grouped into as few takes as keep the speaker from running dry
    (speech_stream.ReplySpeaker), since each take resets pitch.
    """

    def __init__(self, t: turn.Turn, plan: _Plan) -> None:
        self.t, self.plan = t, plan
        self.epoch = turn.stop_epoch()
        self.started = time.time()
        self.parts: list[str] = []
        self.first = True
        self.echo: str | None = None  # a first sentence that only asks the question back
        self.asked_back = False  # "¿Y tú?" said once this reply
        # A looked-up answer to a short factual question is its first sentence.
        self.one_sentence = bool(t.grounding) and reply_polish.is_factoid(t.english or t.transcript)
        self.base = turn.B.audio_url_base()
        self.speaker = speech_stream.ReplySpeaker(self._publish, stopped=self.stopped)

    def stopped(self) -> bool:
        """Whether an interruption ("stop") came since the reply began."""
        return turn.stop_epoch() != self.epoch

    def _publish(self, chunk: str, _stage: str) -> str | None:
        if self.stopped():
            return None
        wav: str | None = turn.B.synthesize(chunk, lang=self.t.language, **self.plan.tone)
        if wav:
            if not self.t.quiet:
                settings.mqtt_publish(
                    self.t.play_topic, {"audio_url": f"{self.base}/audio/{Path(wav).name}"}
                )
            log.info("Chunk published: %s", chunk[:60])
        return wav

    def _ask(self, hint: str | None) -> Generator[str, None, None]:
        t, direction = self.t, self.plan.direction
        return turn.B.ask_llm_stream(
            t.transcript,
            conversation_id=t.conversation_id,
            extra_context=t.extra_context,
            max_tokens_override=t.max_tokens or (direction and direction.max_tokens),
            temperature_override=_GROUNDED_TEMPERATURE
            if t.grounding
            else (direction and direction.temperature),
            grounding_context=t.grounding,
            grounding_mode=t.grounding_mode,
            language=t.language,
            turn_hint=hint,
            **({"talk": True} if self.plan.talk_turn else {}),
        )

    def _flaw(self, sentence: str) -> str | None:
        """Why a sentence can't be said (a prompt read-back, an invented fact), as a retry hint."""
        if reply_guard.leaked(sentence, self.plan.guard):
            log.info("Leak dropped: %r", sentence)
            return reply_guard.OWN_WORDS_HINT
        bad = claims.unsupported(sentence, self.plan.facts) if self.plan.facts is not None else []
        if bad:
            log.info(
                "Invented %s dropped: %r", ", ".join(f"{c.kind}:{c.text}" for c in bad), sentence
            )
            return claims.RETRY_HINT
        return None

    def sentences(self) -> Iterator[str]:
        """The model's sentences, minus the flawed ones.

        One more ask (the unsaved first try dropped) when the reply opens with
        a flawed sentence, or with "not for me" to something plainly said to
        her (reply_guard.py).
        """
        hint, retried, said = self.plan.hint, False, 0
        while True:
            stream, redo = self._ask(hint), None
            for sentence in stream:
                flaw = self._flaw(sentence)
                first_try = not said and not retried
                if flaw is not None:
                    if first_try:
                        redo = flaw
                        break
                    continue
                if (
                    first_try
                    and not self.t.grounding
                    and reply_guard.dismissal(sentence)
                    and reply_guard.addressed(self.t.transcript)
                ):
                    log.info("Dismissal to a question, asking again: %r", sentence)
                    redo = reply_guard.ADDRESSED_HINT
                    break
                said += 1
                yield sentence
            if redo is None:
                return
            stream.close()  # never finished, so never saved to the history
            hint, retried = "\n".join(filter(None, [self.plan.hint, redo])), True

    def _say(self, sentence: str) -> None:
        self.parts.append(sentence)
        if not self.first:
            self.speaker.add(sentence)
            return
        turn_timing.add("llm_first", time.time() - self.started)
        settings.mqtt_publish("antigua/status", {"state": "speaking"})
        self.first = False
        head, rest = split_first(sentence)
        self.speaker.add(head)
        if rest:
            self.speaker.add(rest)

    def _say_instead(self, sentence: str) -> None:
        """Replace a suggestive first sentence with "I misheard", the whole reply."""
        self.parts.append(sentence)
        self.first = False
        settings.mqtt_publish("antigua/status", {"state": "speaking"})
        self.speaker.add(sentence)

    def _skipped(self, sentence: str) -> bool:
        """Whether to leave this sentence unsaid: a factoid's extra, an echo, a second ask-back."""
        t = self.t
        if self.one_sentence and not self.first:
            log.info("Factoid extra not spoken: %r", sentence)  # still in the history
            return True
        heard = t.transcript
        if (
            self.first
            and self.echo is None
            and (
                reply_polish.is_echo(sentence, heard)
                or reply_polish.is_empty_opener(sentence, heard)
            )
        ):
            self.echo = sentence  # "What's up?" / "Great question!": dropped if anything follows
            return True
        if reply_polish.is_ask_back(sentence):
            if self.asked_back:
                log.info("Second ask-back dropped: %r", sentence)
                return True
            self.asked_back = True
        return False

    def take(self, sentence: str) -> bool:
        """Polish and speak one sentence.

        Args:
            sentence: The model's next sentence.

        Returns:
            False when the reply ends here.
        """
        t = self.t
        heard = t.english or t.transcript
        sentence = reply_polish.polish(
            sentence, lang=t.language, heard=heard, grounded=bool(t.grounding)
        ).text
        if self._skipped(sentence):
            return True
        if self.echo:
            log.info("Echo dropped: %r", self.echo)
            self.echo = ""
        if not t.grounding and clean.suggestive(sentence, t.transcript):
            # Nothing suggestive is ever spoken: replace it, or end the reply here.
            log.info("Clean: dropped %r", sentence)
            if self.first:
                self._say_instead(clean.MISHEARD_ES if t.language == "es" else clean.MISHEARD)
            return False
        if self.first and self.plan.talk:
            pack = self.plan.pack
            choices = pack.style_or("fillers_es" if t.language == "es" else "fillers", None)
            rate = pack.style_or("filler_rate", 0.0)
            sentence = fillers.shape(
                sentence,
                t.conversation_id,
                lang=t.language,
                heard=heard,
                rate=rate,
                choices=choices,
            )
        self._say(sentence)
        return True

    def run(self) -> None:
        """Stream the whole reply, then wait for the last audio to be made."""
        try:
            for sentence in self.sentences():
                if self.stopped():
                    log.info("LLM stream cut off by an interruption")
                    break
                if not self.take(sentence):
                    break
            if self.first and self.echo:  # the echo was all she said: better than silence
                self._say_instead(self.echo)
        finally:
            self.speaker.join()
        for stage, secs in self.speaker.stages.items():
            turn_timing.add(stage, secs)
        if self.speaker.first_audio_at is not None and not self.t.quiet:
            turn_timing.audio_out(self.speaker.first_audio_at)
        if len(self.speaker.chunks) > 1:
            turn_timing.note("chunks", len(self.speaker.chunks))


def answer(t: turn.Turn, route: str) -> turn.Response:
    """Answer the turn with the model, streamed sentence by sentence.

    Args:
        t: The turn, possibly already grounded by a skill.
        route: Where the turn was routed ("llm", "search", "role", ...).

    Returns:
        The reply (its audio already published while streaming).
    """
    followups.sweep_topics()
    _ground(t, route)
    direction, canned = _direct(t, route)
    if canned is not None:
        return canned
    if _wants_search(t, route, direction):
        researched = _search(t)
        if researched is not None:
            return researched
    plan = _plan(t, route, direction)
    settings.mqtt_publish("antigua/status", {"state": "thinking"})
    reply = _Reply(t, plan)
    reply.run()
    llm_time = round(time.time() - reply.started, 2)
    if reply.parts:
        response = " ".join(reply.parts)
        persona.record(direction, response)
        log.info("LLM stream [%.2fs]: %s", llm_time, response)
        people.after_reply(t, response)
        return turn.resp(t, response, None, streaming=True, llm_time=llm_time)
    lang = "es" if t.language == "es" else "en"  # the model said nothing
    return turn.resp(
        t, _NOT_SURE[lang], turn.B.synthesize(_NOT_SURE[lang], lang=lang), llm_time=llm_time
    )
