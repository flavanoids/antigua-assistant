"""The Antigua pipeline, written once and shared by both servers.

A spoken turn is transcribed (``run_pipeline``) and then handled exactly as
a typed one (``dispatch_text``), in this order:

1. Conversation mode: "let's chat" starts one; while it's on, every turn
   must pass the addressee check.
2. Spanish commands run as the English the skills understand; household
   shortcuts stand for a request or a playlist.
3. ``BEFORE_ROUTING``: ringing alarms, pending questions and screen or
   recipe modes, which take bare words ("yes", "six", "next").
4. ``classify()`` picks the route (its order lives in ROUTE_ORDER and is
   covered by tests/fixtures/routing.yaml); follow-ups about what was just
   talked about go first, then the route's handler from ``HANDLERS``.
5. Whatever no skill answered goes to the model (answer.py).

Backend differences (whisper.cpp vs faster-whisper, 4b vs 0.8b, remote vs
local TTS) are injected via the turn.Backend dataclass; ``init(backend)``
must be called once at startup, after settings.configure().
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from threading import Thread
from typing import TYPE_CHECKING, TypedDict

from . import (
    answer,
    capabilities,
    chat,
    conversation_state,
    flight_watch,
    focus,
    house_now,
    howto,
    mcp_client,
    netstatus,
    persona,
    recipe_session,
    settings,
    shortcuts,
    turn,
    turn_timing,
    voices,
)
from .classify import classify
from .intents import utility
from .intents.followup import LEANS_BACK
from .intents.transcript import (
    correct_transcript,
    is_garbage_transcript,
    strip_wake_prefix,
)
from .intents.weather import WEATHER_TOPIC_RE
from .skills import (
    announce,
    calc,
    chance,
    commute,
    display,
    flights,
    followups,
    funny_sound,
    games,
    images,
    knowledge,
    lights,
    lists,
    maps,
    media,
    memory,
    news,
    outlets,
    people,
    places,
    presence,
    readings,
    recipe,
    recipe_favorites,
    repeat,
    repeat_after_me,
    research,
    search,
    security,
    send_to_phone,
    spelling,
    sports,
    stopwatch,
    substitution,
    sysinfo,
    time_date,
    timers,
    tv,
    unsupported,
    voice_training,
    watch,
    weather,
)
from .skills import help as help_skill
from .skills import howto as howto_skill
from .skills import voices as voices_skill
from .spanish import to_english_command

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Unpack

    Handler = Callable[[turn.Turn], turn.Response | None]

log = logging.getLogger("antigua_core")

_SPEAKER_WAIT_S = 5.0  # generous: speaker ID normally takes < 0.5 s
_SECOND_OPINION_MAX_WORDS = 4
_UNMATCHED = ("llm", "search", "garbage")
# Information routes that give way when the turn asks her to play along.
_PLAY_YIELDS = frozenset({"weather", "search", "news", "knowledge"})
# These fall back to the model, which answers from what it knows (offline_hint).
_OFFLINE_TO_LLM = ("search", "knowledge")
_NOT_ROUTED = ("llm", "unsupported", "garbage", "capability")
_GREETING_LEAD = re.compile(
    r"^(?:(?:hey|hi|hello|okay|ok|so|listen|what'?s up|how'?s it going)(?: there)?[,.!?]*\s+)+",
    re.IGNORECASE,
)


# ── Start-up ─────────────────────────────────────────────────────────────────


def init(backend: turn.Backend) -> None:
    """Install the server's backend; call once at start-up, after settings.configure().

    Args:
        backend: What this server can do (STT, the model, TTS, devices).
    """
    turn.B = backend
    turn.reply_observers[:] = [people.note_named]  # every reply: the people it names
    outlets.reset()  # learn HA's plug names now, so new plugs route from turn one
    if settings.FLIGHTS_ENABLED and getattr(turn.B, "commute", None) is not None:
        flight_watch.get().drive_fn = turn.B.commute.drive_seconds
    house_now.install(_house_sources())


def _house_sources() -> house_now.Sources:
    """Where the chat turn's true facts come from (house_now.py).

    A capability this server lacks is no line, not a guess.
    """
    wp, music, pineda = (getattr(turn.B, k, None) for k in ("weather_provider", "music", "pineda"))
    now_playing = getattr(music, "now_playing", None)
    has_timers = getattr(turn.B, "timers", None) is not None
    return house_now.Sources(
        weather=(lambda: house_now.weather_line(wp.get())) if wp is not None else None,
        music=(lambda: house_now.music_line(now_playing())) if callable(now_playing) else None,
        display=(lambda: house_now.display_line(pineda.status())) if pineda is not None else None,
        timers=timers.format_active_timers if has_timers else None,
    )


def cleanup_pending() -> None:
    """Expire stale conversation state; called from the cleanup loop."""
    conversation_state.sweep_all()
    followups.sweep_topics()


# ── Routing tables ───────────────────────────────────────────────────────────

HANDLERS: dict[str, Handler] = {
    "stopwatch": stopwatch.handle,
    "spell": spelling.handle,
    "random": chance.handle,
    "help": help_skill.handle,
    "capability": help_skill.handle_capability,
    "repeat": repeat.handle,
    "mute": tv.handle_mute,
    "volume_set": tv.handle_volume_set,
    "climate": readings.handle_climate,
    "sysinfo": sysinfo.handle,
    "air": readings.handle_air,
    "hours": places.handle_hours,
    "market": readings.handle_market,
    "unsupported": unsupported.handle,
    "ambient": media.handle_ambient,
    "funny_sound": funny_sound.handle,
    "volume": tv.handle_volume,
    "podcast": media.handle_podcast,
    "music": media.handle_music,
    "govee": lights.handle,
    "tv": tv.handle,
    "security": security.handle,
    "outlets": outlets.handle,
    "flights": flights.handle,
    "game": games.handle,
    "pineda": display.handle,
    "time_date": time_date.handle,
    "weather": weather.handle,
    "display": display.handle_youtube,
    "memory_household": memory.handle_household,
    "memory_pref": memory.handle_pref,
    "memory_save": memory.handle_save,
    "memory_forget_content": memory.handle_forget_content,
    "memory_forget_last": memory.handle_forget_last,
    "medicine_query": memory.handle_medicine_query,
    "list_add": lists.handle_add,
    "list_query": lists.handle_query,
    "list_remove": lists.handle_remove,
    "timer_cancel": timers.handle_timer_cancel,
    "timer_add": timers.handle_timer_add,
    "alarm_skip": timers.handle_alarm_skip,
    "alarm_change": timers.handle_alarm_change,
    "timer_pause": timers.handle_timer_pause,
    "timer_reset": timers.handle_timer_reset,
    "timer_status": timers.handle_timer_status,
    "snooze": timers.handle_snooze,
    "timer_set": timers.handle_timer_set,
    "alarm_set": timers.handle_alarm_set,
    "reminder_set": timers.handle_reminder_set,
    "announce": announce.handle,
    "presence": presence.handle,
    "arrival_reminder": timers.handle_arrival_reminder,
    "calc": calc.handle,
    "commute": commute.handle,
    "sports": sports.handle,
    "shows": watch.handle_shows,
    "movies": watch.handle_movies,
    "news": news.handle,
    "recipe": recipe.handle,
    "substitution": substitution.handle,
    "knowledge": knowledge.handle,
    "search": search.handle,
    "research": research.handle,
    # "memory_query" and "llm" are answered by the model (answer.py).
}

# Run before the garbage filter and routing, in this order; the first that
# answers ends the turn. Most take a bare word ("yes", "six", "both",
# "Midtown", "next") that the garbage filter would throw away.
BEFORE_ROUTING: tuple[Handler, ...] = (
    # "stop" / "I'm up" silences an alarm: first, so a "stop" never reaches
    # the music or a pending question.
    timers.handle_ringing,
    # "yes" / "maybe later" to "your new voice is ready": only on the offer's
    # own conversation.
    voices_skill.handle_offer,
    # "switch to Ana's voice", "whose voice is this": ahead of voice training
    # (which takes "whose voice") and the clock mode ("go back"); a bare name
    # is only taken if it's a pack.
    voices_skill.handle_switch,
    # "train my voice", and every answer inside a session ("yes", "ready", a
    # name): ahead of the pending questions.
    voice_training.handle,
    memory.handle_pending,  # pending memory: a bare one-word name
    timers.handle_pending_reminder,  # "what time tomorrow?": a bare "six"
    timers.handle_pending_set,  # "for what time?" / "for how long?": a bare "7"
    media.handle_pending_podcast,  # "want Friday's episode?": "yes"
    commute.handle_pending,  # "which Mel's Diner?": "Midtown"
    flights.handle_pending_bags,  # "are they checking bags?": "yes" / "just carry-ons"
    repeat_after_me.handle_pending,  # after "repeat after me": any line at all, said back
    repeat_after_me.handle,  # "repeat after me" (": <line>"), ahead of the garbage filter
    # "send this recipe / my grocery list to my phone": ahead of the recipe
    # session, which would take "recipe".
    send_to_phone.handle,
    display.handle_pending_reboot,  # "Reboot the display?": "yes"
    timers.handle_pending_timer_choice,  # "which timer?": "both", "first"
    # "pause" / "resume" / "quit" while a game is up: ahead of the music,
    # which takes bare "pause".
    games.handle_bare,
    display.handle_screen_turn,  # "turn the screen tall" / "rotate the screen"
    display.handle_pair_code,  # "show the pairing code" / "pair my phone"
    # "clock mode" / "back to the dashboard": ahead of the recipe card and
    # the session, which take "go back".
    display.handle_clock_mode,
    # "show the recipe again": ahead of the session, which would take "go
    # back" as a step.
    recipe.handle_display,
    # "favorite this recipe", "show my favorite recipes": ahead of the recipe
    # route, which would take them as dishes.
    recipe_favorites.handle_box,
    recipe.handle_dish,  # "recipes for what?": "chia seed pudding"
    # "B" / "the second one" while recipe choices are up: ahead of the
    # pictures' "show me B".
    recipe.handle_pick,
    # "next" / "back" while a picture collage is up: ahead of the recipe
    # session and the music.
    images.handle_nav,
    # "walk me through ...": ahead of the session, so a new guide replaces
    # the open recipe or guide.
    howto_skill.handle,
    # cooking: "next", "how much salt?": before music, so a bare "next" is
    # the next step.
    recipe.handle_session,
    media.handle_music_correction,  # "no, the Adele one" right after a play by name
)

# Follow-ups about what was just talked about, ahead of the route's own
# handler, with the route each is timed as: "show it on the map", "graph
# that", "what time do they close?", "is it on Netflix?", "show me".
_FOLLOW_UPS: tuple[tuple[Handler, str], ...] = (
    (maps.handle_map, "map"),
    (maps.handle_chart, "chart"),
    (maps.handle_place_followup, "place_followup"),
    (watch.handle_show_followup, "show_followup"),
    (watch.handle_movie_followup, "movie_followup"),
    (knowledge.handle_display, "profile_display"),
)


# ── Speech to text ───────────────────────────────────────────────────────────


def run_pipeline(
    audio_path: str,
    conversation_id: str = "",
    *,
    follow_up: bool = False,
    play_topic: str = "antigua/play",
) -> turn.Response:
    """Transcribe a spoken turn and handle it.

    Speaker ID runs in a thread alongside STT (both read the same WAV, so on
    a capable backend it costs about no wall-clock time; on the fallback
    there is none).

    Args:
        audio_path: The recording.
        conversation_id: The conversation it belongs to; a new one if empty.
        follow_up: Said in the follow-up window, without the wake word.
        play_topic: Where the reply plays.

    Returns:
        The reply.
    """
    turn_timing.start()
    settings.mqtt_publish("antigua/status", {"state": "transcribing"})
    who: dict[str, str | None] = {}
    speaker_thread = _start_speaker_id(audio_path, who)
    followups.sweep_topics()
    prefer = conversation_state.language_of(conversation_id)
    with turn_timing.timed("stt"):
        stt = (
            turn.B.transcribe(audio_path, prefer=prefer)
            if prefer
            else turn.B.transcribe(audio_path)
        )
    language = stt.get("language", "en")
    if stt.get("lang_probs"):
        log.info("STT language: %s %s", language, stt["lang_probs"])
    transcript = strip_wake_prefix(correct_transcript(stt["text"]))
    if language == "en":  # medium.en is English-only
        with turn_timing.timed("stt_second"):
            transcript = _second_opinion(audio_path, transcript)
    if speaker_thread is not None:
        with turn_timing.timed("speaker_wait"):
            speaker_thread.join(timeout=_SPEAKER_WAIT_S)
    return dispatch_text(
        transcript,
        conversation_id=conversation_id,
        follow_up=follow_up,
        speaker=who.get("person"),
        stt_time=stt["time_s"],
        confidence=stt.get("confidence", 1.0),
        play_topic=play_topic,
        audio_path=audio_path,
        language=language,
    )


def _start_speaker_id(audio_path: str, who: dict[str, str | None]) -> Thread | None:
    """Recognise the speaker into ``who["person"]`` on a thread, if this server can."""
    identify = turn.B.identify_speaker
    if identify is None:
        return None

    def run() -> None:
        try:
            who["person"] = identify(audio_path)
        except Exception:  # unknown speaker: the turn goes on, and asks if it must
            log.warning("Speaker ID failed, falling through to disambiguation", exc_info=True)
            who["person"] = None

    thread = Thread(target=run, daemon=True)
    thread.start()
    return thread


def _second_opinion(audio_path: str, transcript: str) -> str:
    """Ask medium.en about a short unmatched transcript heard over music.

    Over music, small.en turns one-word commands into nonsense ("Pause" ->
    "Follow us", answered by the model). Its version (~2 s) is kept only if
    it matches a skill.
    """
    careful = turn.B.transcribe_careful
    if (
        careful is None
        or turn.B.music is None
        or not transcript.strip()
        or len(transcript.split()) > _SECOND_OPINION_MAX_WORDS
        or classify(transcript) not in _UNMATCHED
        or not turn.B.music.playing()
    ):
        return transcript
    try:
        better = strip_wake_prefix(correct_transcript(careful(audio_path)["text"]))
    except Exception as e:  # the first transcript stands
        log.warning("STT second opinion failed: %s", e, exc_info=True)
        return transcript
    if better.strip() and classify(better) not in _UNMATCHED:
        log.info("STT second opinion: %r -> %r", transcript, better)
        return better
    log.info("STT second opinion kept %r (medium heard %r)", transcript, better)
    return transcript


# ── Conversation mode ────────────────────────────────────────────────────────


class TurnExtras(TypedDict, total=False):
    """What a caller may say about a turn besides its words."""

    speaker: str | None
    stt_time: float
    confidence: float
    quiet: bool  # a dry run: nothing plays on the satellite
    play_topic: str
    audio_path: str | None
    language: str
    source: str  # "voice" or "phone"


@dataclass(frozen=True)
class _Extras:
    speaker: str | None = None
    stt_time: float = 0.0
    confidence: float = 1.0
    quiet: bool = False
    play_topic: str = "antigua/play"
    audio_path: str | None = None
    language: str = "en"
    source: str = "voice"


def dispatch_text(
    transcript: str,
    conversation_id: str = "",
    *,
    follow_up: bool = False,
    **kw: Unpack[TurnExtras],
) -> turn.Response:
    """Handle a turn's words, spoken or typed, in conversation mode if it's on.

    A text request (tests, the /pipeline_text endpoint, the phone) drives the
    exact path a spoken turn does. While conversation mode is on, replies
    carry chat_mode so the mic keeps listening without the wake word.

    Args:
        transcript: The words.
        conversation_id: The conversation; a new one if empty.
        follow_up: Said in the follow-up window, without the wake word.
        **kw: The turn's extras (TurnExtras).

    Returns:
        The reply.
    """
    if not conversation_id:
        conversation_id = os.urandom(8).hex()
    turn_timing.start()
    extras = _Extras(**kw)
    if extras.quiet and extras.source != "phone":
        turn_timing.note("qa", 1)  # /pipeline_text QA: energy.py keeps it out of the totals
    try:
        result = _chat_gate(transcript, conversation_id, extras, follow_up=follow_up)
        if result is None:
            result = _dispatch_text(transcript, conversation_id, follow_up=follow_up, **kw)
    finally:
        turn_timing.finish()
        voices.speak_for_turn(None)
    if result.get("response") and not extras.quiet:
        repeat.note_said(result["response"])
    if chat.active(conversation_id):
        if result.get("end_conversation"):
            chat.end(conversation_id, "nothing to answer")
        else:
            chat.note_reply(
                conversation_id, result.get("response", ""), bool(result.get("expects_reply"))
            )
            result["chat_mode"] = True
    return result


def _addressed_in_chat(text: str, last: str) -> bool:
    check = turn.B.check_addressed
    if check is None:
        return True
    with turn_timing.timed("addressee"):
        return bool(check(text, last))


def _chat_gate(
    transcript: str, conversation_id: str, extras: _Extras, *, follow_up: bool
) -> turn.Response | None:
    """Start, end and guard conversation mode; None to carry on with the turn."""
    text = (transcript or "").strip()
    t = turn.Turn(
        text,
        conversation_id,
        extras.stt_time,
        quiet=extras.quiet,
        play_topic=extras.play_topic,
        language=extras.language,
    )
    if chat.active(conversation_id):
        if chat.is_end(text):
            chat.end(conversation_id, "goodbye")
            return turn.speak(t, chat.goodbye())
        if (
            follow_up
            and text
            and chat.needs_check(conversation_id)
            and not is_garbage_transcript(text)
            and not _addressed_in_chat(text, chat.last_reply(conversation_id))
        ):
            # The TV, people talking to each other, her own echo: say nothing.
            chat.end(conversation_id, "not addressed to her")
            return turn.resp(t, "", "", end_conversation=True)
        return None
    if not chat.is_start(text):
        return None
    if turn.B.check_addressed is None:
        return turn.speak(t, "Chatting needs the main server, but ask me anything.")
    chat.begin(conversation_id)
    if turn.B.set_history_limit is not None:
        turn.B.set_history_limit(conversation_id, settings.CHAT_MAX_HISTORY)
    reply = chat.opener()
    if turn.B.remember_exchange is not None:
        turn.B.remember_exchange(conversation_id, text, reply)
    return turn.speak(t, reply)


# ── Handling a turn ──────────────────────────────────────────────────────────


@dataclass
class _Words:
    """A turn's words: what to route, what was heard, and in which language."""

    transcript: str
    heard: str
    language: str
    english: str = ""  # a Spanish turn's English, for the model and the checks
    shortcut: shortcuts.Match | None = None


def _routable_english(transcript: str) -> tuple[str, str]:
    """(what to route, the English) for a Spanish request that isn't a known command.

    Its English is routed, so the weather, people, timers... all work in
    Spanish. Plain chat keeps the Spanish words, and the reply comes back in
    Spanish either way.
    """
    translate = turn.B.translate_to_english
    english = translate(transcript) if translate is not None else None
    if not english:
        return transcript, ""
    bare = _GREETING_LEAD.sub("", english)  # "¿Qué onda? ¿A qué hora…" -> "What time…"
    routed = next((c for c in (english, bare) if classify(c) not in _NOT_ROUTED), transcript)
    return routed, bare or english


def _words(transcript: str, language: str) -> _Words:
    """Translate a Spanish turn for routing, and find a household shortcut.

    A Spanish command runs as the English one the skills understand, and the
    turn is Spanish from here on whatever STT detection said: a two-word
    "Siguiente canción" is too short to detect but plainly Spanish.
    """
    heard = transcript or ""
    words = _Words(transcript, heard, language)
    command = to_english_command(transcript) if transcript else None
    if command:
        log.info("Spanish command: %r -> %r", transcript, command)
        words.transcript, words.language, words.english = command, "es", command
    elif language == "es" and transcript:
        words.transcript, words.english = _routable_english(transcript)
    # A household shortcut (server/config/shortcuts.yaml): "play classic for
    # the dogs" stands for a request, or for one exact playlist.
    match = shortcuts.match(words.transcript) if words.transcript else None
    if match is None and heard and heard != words.transcript:
        match = shortcuts.match(heard)
    if match is not None:
        if match.shortcut.do:
            words.transcript = shortcuts.command(match)
        log.info(
            "Shortcut: %r -> %r",
            heard,
            words.transcript if match.shortcut.do else match.shortcut.play,
        )
    words.shortcut = match
    return words


def _speaker_language(speaker: str | None) -> str | None:
    """A known voice's language from voice training ("en", "es", "both"), or None."""
    trainer = turn.B.voice_trainer
    if not speaker or trainer is None:
        return None
    try:
        language: str | None = (trainer.profiles.person(speaker) or {}).get("language")
    except Exception:  # a preference, never a reason to fail a turn
        log.debug("Speaker language for %s unavailable", speaker, exc_info=True)
        return None
    return language


def _note_conversation(conversation_id: str, speaker: str | None, language: str) -> None:
    """Remember who spoke and the conversation's language, for the next follow-up.

    Spanish holds for someone whose voice profile says they speak only
    Spanish (a short "sí" or "órale" is what language ID gets wrong); a
    clearly English follow-up still comes out English (stt.pick_language).
    """
    expires = time.time() + conversation_state.LANGUAGE_TTL
    if speaker:
        conversation_state.speakers[conversation_id] = {"who": speaker, "expires": expires}
    if language == "es" or _speaker_language(speaker) == "es":
        conversation_state.languages[conversation_id] = {"lang": "es", "expires": expires}
    else:
        conversation_state.languages.pop(conversation_id, None)


def _before_routing(t: turn.Turn) -> turn.Response | None:
    # A cook session's turns ("next", "how much salt") are cooking, whoever owns it.
    if recipe_session.current() is not None:
        voices_skill.swap_for_topic(t, "recipe")
    for handler in BEFORE_ROUTING:
        result = handler(t)
        if result is not None:
            return result
    return None


def _play_shortcut(t: turn.Turn, match: shortcuts.Match) -> turn.Response:
    """Play a shortcut's playlist ("classic for the dogs")."""
    turn_timing.set_route("music")
    if turn.B.music is None:
        return turn.speak(t, "I can't play music right now.")
    s = match.shortcut
    reply: str = turn.B.music.play_uri(s.play, match.speaker, s.shuffle, volume=s.volume)
    return turn.speak(t, reply, action="shortcut_play", starts_playback=reply.startswith("Playing"))


def _heard_nothing(t: turn.Turn, *, follow_up: bool) -> turn.Response:
    """End a turn with no words, or one that isn't a command, silently.

    Nearly always a false wake (2026-10-15: every "didn't catch that" in a
    week of kitchen logs answered the TV or chatter). A fresh wake gets the
    soft chat-end cue so a real request knows to try again.
    """
    log.info("Empty/garbage transcript — ending silently")
    t.transcript = ""
    return turn.dismiss(t, cue=not follow_up)


def _near_miss(t: turn.Turn) -> str | None:
    """Reword a command no skill claimed that's in a skill's area, and route it again.

    "Start playing music." is reworded the way the skill expects, when the
    skill is harmless to run and the rewording lands on it; t.transcript is
    then the rewording. Otherwise the "can't" handler suggests the phrasing.
    """
    if chat.active(t.conversation_id):
        return None
    cap = capabilities.near_miss(t.transcript)
    if cap is None or not cap.act:
        return None
    reworded = utility.reword(t.transcript)
    if not reworded:
        return None
    route = classify(reworded)
    if route not in cap.routes:
        return None
    log.info("Near miss: %r -> %r (%s)", t.transcript, reworded, route)
    t.transcript = reworded
    return route


def _route(t: turn.Turn) -> str:
    """The turn's route, after near misses and play-along turns."""
    route = classify(t.transcript)
    if route in ("unsupported", "capability"):
        route = _near_miss(t) or route
    if route in _PLAY_YIELDS and persona.read_turn(t.transcript) == "play":
        # "Do a news anchor voice and tell me it's raining tacos" is a bit to
        # play, not a weather question: a keyword skill mustn't answer it.
        route = "llm"
    return route


def _answered_follow_up(t: turn.Turn, route: str) -> turn.Response | None:
    """Answer a follow-up about what was just talked about, ahead of the route's handler."""
    for handler, label in _FOLLOW_UPS:
        result = handler(t)
        if result is not None:
            turn_timing.set_route(label)
            return result
    # "How old is Beyoncé?", "show me Harry" (a role question is never a "show me").
    for by_route in (knowledge.handle_age, people.handle_show):
        result = by_route(t, route)
        if result is not None:
            return result
    return None


def _grounded_follow_up(t: turn.Turn, route: str) -> str | None:
    """The route the model answers as, when the turn was just grounded as a follow-up.

    "Who is the president of France" (Wikidata), "can I use a hand mixer?"
    while cooking (the recipe), "was she married?" right after "who was
    Frida Kahlo" (the article).
    """
    if people.grounds_role(t, route):
        return "role"
    if followups.recipe_question(t, route):
        return "recipe_question"
    if followups.knowledge_followup(t, route):
        return "knowledge_followup"
    return None


def _wake_addressed(t: turn.Turn) -> bool:
    """Whether a fresh wake word's turn was said to her at all (not the TV, not chatter)."""
    check = turn.B.check_addressed
    if check is None:
        return True
    last = turn.B.last_reply(t.conversation_id) if turn.B.last_reply is not None else ""
    started = time.time()
    with turn_timing.timed("addressee"):
        ok = bool(check(t.english or t.transcript, last, after_wake=True))  # it reads English
    log.info("Wake addressee [%.2fs]: %s", time.time() - started, "yes" if ok else "no — dismissed")
    return ok


def _delegated(t: turn.Turn, route: str) -> turn.Response | None:
    """The reply from a mesh peer that handles this route, if one does."""
    mesh = turn.B.mesh_router
    if (
        mesh is None
        or not getattr(mesh, "should_delegate", None)
        or not mesh.should_delegate(route)
    ):
        return None
    peer, _ = mesh.find_peer_for_route(route)
    if not peer:
        return None
    delegated = mesh.delegate(
        peer, t.transcript, route=route, speaker=t.speaker, conversation_id=t.conversation_id
    )
    if not delegated.get("handled"):
        return None
    return turn.speak(t, delegated.get("reply", ""), action=delegated.get("action"))


def _log_followup_miss(t: turn.Turn, route: str) -> None:
    """Log a turn that leans on an earlier one while something is in focus, but no rule took.

    grep 'followup_miss', then widen intents/followup.py.
    """
    f = focus.get()
    if route == "llm" and f is not None and LEANS_BACK.search(t.transcript):
        label = "favorite" if getattr(f.data, "private", False) else f.label
        log.info("followup_miss: %r (focus %s %r, %.0fs ago)", t.transcript, f.kind, label, f.age())


def _gate(t: turn.Turn, route: str, *, follow_up: bool) -> tuple[turn.Response | None, str]:
    """(a reply that ends the turn, the route to go on with) for a turn about to be handled.

    After a fresh wake word, a turn nothing would claim is checked as said
    to her at all: the TV and people talking to each other set off the wake
    word as often as a real request does. Offline, online-only requests say
    so at once, and searches go to the model.
    """
    if route in ("llm", "unsupported") and not follow_up and not chat.active(t.conversation_id):
        if route == "llm" and netstatus.online():
            answer.start_search_router(t)
        if not _wake_addressed(t):
            return turn.dismiss(t), route
    if netstatus.online():
        return None, route
    reply = sysinfo.offline_reply(t, route)
    if reply is None and route in _OFFLINE_TO_LLM:
        route = "llm"
    return reply, route


def _handled(t: turn.Turn, route: str) -> turn.Response | None:
    """The route's handler (or a mesh peer's) reply, or None for the model."""
    result = _delegated(t, route)
    if result is not None:
        return result
    handler = HANDLERS.get(route)
    result = handler(t) if handler is not None else None
    if result is None and route == "llm":
        # It may still be music in words the patterns don't know ("throw on
        # some Ne-Yo"): the model restates it, parse_music runs it.
        result = media.handle_music_fallback(t)
    return result


def _routed(t: turn.Turn, route: str, *, follow_up: bool) -> turn.Response:
    """Handle a routed turn: follow-ups, the wake and offline gate, the handler, the model."""
    result = _answered_follow_up(t, route)
    if result is not None:
        return result
    grounded = _grounded_follow_up(t, route)
    if grounded is not None:
        reply = answer.answer(t, grounded)
        return recipe.recipe_reply(reply) if grounded == "recipe_question" else reply
    result, route = _gate(t, route, follow_up=follow_up)
    if result is None:
        result = _handled(t, route)
    if result is not None:
        return result
    _log_followup_miss(t, route)
    return answer.answer(t, route)


def _dispatch_text(
    transcript: str,
    conversation_id: str = "",
    *,
    follow_up: bool = False,
    **kw: Unpack[TurnExtras],
) -> turn.Response:
    """Everything after STT and conversation mode: words, pre-routing, routing, the model."""
    if not conversation_id:
        conversation_id = os.urandom(8).hex()
    extras = _Extras(**kw)
    words = _words(transcript, extras.language)
    t = turn.Turn(
        words.transcript,
        conversation_id,
        extras.stt_time,
        speaker=extras.speaker,
        quiet=extras.quiet,
        play_topic=extras.play_topic,
        audio_path=extras.audio_path,
        language=words.language,
        source=extras.source,
    )
    t.english = words.english if words.language == "es" else ""
    t.heard = words.heard
    path = extras.source if extras.source == "phone" else "text" if extras.quiet else "voice"
    mcp_client.begin_turn(words.transcript or "", extras.speaker, conversation_id, path=path)
    _note_conversation(conversation_id, extras.speaker, words.language)
    result = _before_routing(t)
    if result is not None:
        return result
    if words.shortcut is not None and not words.shortcut.shortcut.do:
        return _play_shortcut(t, words.shortcut)
    if not words.transcript or is_garbage_transcript(words.transcript):
        return _heard_nothing(t, follow_up=follow_up)
    log.info("STT [%.2fs]: %s", extras.stt_time, words.transcript)
    if howto.HOWTO_SHAPED.match(words.transcript):
        howto_skill.last_question.update(q=words.transcript, at=time.time())
    settings.mqtt_publish(
        "antigua/transcript", {"text": words.transcript, "confidence": extras.confidence}
    )
    route = _route(t)
    turn_timing.set_route(route)
    voices_skill.swap_for_topic(t, route)
    # grep 'weather_intent_miss': weather-ish, but the routing regexes didn't
    # claim it; widen _WEATHER_ROUTE_RE toward how the household phrases it.
    if route not in ("weather", "garbage") and WEATHER_TOPIC_RE.search(words.transcript):
        log.info("weather_intent_miss: %r (routed %s)", words.transcript, route)
    return _routed(t, route, follow_up=follow_up)
