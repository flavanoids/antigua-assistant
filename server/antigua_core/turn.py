"""What every skill shares: the backend, the turn, and how a reply is said.

A skill handler receives a :class:`Turn` and answers with one of the reply
builders here: :func:`speak` (synthesize and respond), :func:`ask` (a question
whose answer is taken without the wake word), :func:`dismiss` (no reply at
all) or :func:`resp` (a response around audio that already exists).

:data:`B` is the :class:`Backend` the server installed (``pipeline.init``):
what the primary and the fallback differ on. Skills read it at call time, as
``turn.B``, so a test or the fallback can swap it.

A long reply is spoken a chunk at a time as it is synthesized
(:func:`publish_audio`); :func:`request_stop` (the wake word interrupting)
stops that between chunks.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import audio_jingle, settings, turn_timing, voices
from .spanish import reply_in_spanish

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping
    from concurrent.futures import Future

log = logging.getLogger("antigua_core")

Response = dict[str, Any]
"""What a turn returns to the server: transcript, reply text, audio and flags."""


@dataclass
class Backend:
    """What the primary and fallback genuinely differ on.

    Required: STT, LLM streaming, TTS, and where audio URLs point.
    Optional capabilities default to None; a route whose capability is absent
    answers with a spoken "can't do that from here" instead of failing.
    """

    transcribe: Callable[..., dict[str, Any]]  # (audio_path, hotwords=None) -> {"text", ...}
    synthesize: Callable[..., str]  # (text, lang="en") -> wav path
    ask_llm_stream: Callable[..., Generator[str, None, None]]
    audio_url_base: Callable[[], str]  # () -> "http://ip:port"
    memory_store: Any
    list_store: Any
    timers: Any
    weather_cache: Any
    news_cache: Any
    # weather.WeatherProvider; None on the legacy/offline fallback backend
    weather_provider: Any = None
    # calc_currency.RatesProvider; None where currency conversion isn't available
    rates_provider: Any = None
    # sports.SportsProvider; None on the legacy/offline fallback backend
    sports_provider: Any = None
    searxng: Any = None
    route_search_with_llm: Callable[..., str | None] | None = None
    # prompt -> the model's reply as JSON text (howto.py writes guides with it)
    write_json: Callable[[str], str] | None = None
    # Music requests no pattern knew, restated as a command (music_router.py).
    route_music_with_llm: Callable[[str], str | None] | None = None
    identify_speaker: Callable[[str], str | None] | None = None
    # Guided voice training (voice_training.Trainer); primary only: the
    # fallback has no speaker embeddings, so the skill says it's unavailable.
    voice_trainer: Any = None
    # A new voice offered once it's built (voice_offer.VoiceOffers); primary only.
    voice_offers: Any = None
    # Slower, more accurate STT (medium.en), for a second opinion on short
    # transcripts heard over music. None = no second opinion.
    transcribe_careful: Callable[[str], dict[str, Any]] | None = None
    # English skill reply -> Spanish, for replies spanish.py has no template
    # for (weather, calc, sports...). None = those stay English.
    translate_to_spanish: Callable[[str], str | None] | None = None
    translate_to_english: Callable[[str], str | None] | None = None
    static_audio_dir: Path | None = None
    # The system prompt as rendered for the active voice pack, so a reply that
    # reads it back can be caught (reply_guard.py). None = no leak check.
    system_prompt: Callable[..., str] | None = None  # (kind="full"|"chat") -> prompt
    # Roku TV + Govee lights through MCP (home_control.HomeControl). Both
    # servers run their own MCP servers, so both normally have this.
    home: Any = None
    # Music (music.MusicControl -> Music Assistant); None where no MA token is set.
    music: Any = None
    # The Eufy cameras and the front door lock through Home Assistant
    # (security.Security); None where no security: block or HA token is set.
    security: Any = None
    # PinedaView (pineda.PinedaClient), the kiosk screen; None where
    # no pineda: url is configured (the fallback, a fresh clone).
    pineda: Any = None
    # Wikipedia + Wikidata (knowledge.WikiKnowledge) for people, history and
    # events; None = those questions go to plain search.
    knowledge: Any = None
    # Real recipes from the web (recipe.RecipeFinder); None = "recipes need
    # the main server".
    recipes: Any = None
    # Drive times from home (commute.CommuteProvider); None = trips go to the LLM.
    commute: Any = None
    # (conversation_id, transcript, reply) -> None: put a skill's reply into
    # the LLM's conversation history, so "I don't get it" after a joke from
    # the bank knows what the joke was. None = skill replies stay out of it.
    remember_exchange: Callable[[str, str, str], None] | None = None
    # A "remember ..." the rules can't place -> "event" | "fact" |
    # "instruction" | None (household_memory.classify_remember). One word
    # out, so the model only sorts; it never writes what's kept.
    classify_memory: Callable[[str], str | None] | None = None
    # (heard, her last line) -> is it meant for her? Conversation mode's guard
    # on plain-speech turns (chat.py). None = no conversation mode here.
    check_addressed: Callable[..., bool] | None = None
    # conversation_id -> her last reply in it ("" if none). The fresh-wake
    # addressee check reads it so "the second one" after a question passes.
    last_reply: Callable[[str], str] | None = None
    # (conversation_id, max messages) -> None: a longer history for a chat.
    set_history_limit: Callable[[str, int], None] | None = None
    # Whose phones are on the Wi-Fi (presence.Presence) and the reminders
    # waiting for someone to get home (presence.ArrivalReminders); None = no
    # presence here.
    presence: Any = None
    arrivals: Any = None
    # Speaking on other rooms' speakers (announce.Announcer); None = none set up.
    announcer: Any = None
    # Distributed mesh skills router: delegates turns across paired Antigua nodes
    mesh_router: Any = None


B: Backend = cast("Backend", None)
"""The installed backend, assigned by ``pipeline.init`` (a test may assign a stand-in)."""


@dataclass
class Turn:
    """One request, from the words heard to the options for answering it."""

    transcript: str
    conversation_id: str
    stt_time: float
    extra_context: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    grounding: str | None = None
    grounding_mode: str | None = None  # "recipe": also run grounding.recipe_claims_ok
    speaker: str | None = None  # from Backend.identify_speaker; None = not confident enough
    # /pipeline_text QA path: suppress antigua/play so a dry run doesn't speak
    # out of the real satellite.
    quiet: bool = False
    # A mic can route its own reply chunks elsewhere (the kitchen bridge plays
    # them on the reSpeaker).
    play_topic: str = "antigua/play"
    audio_path: str | None = None  # the recording, so a skill can re-run STT with hints
    language: str = "en"  # "en" or "es", from STT; picks the LLM hint and TTS voice
    english: str = ""  # a Spanish turn's request in English (translate_to_english), if made
    heard: str = ""  # the words as heard, before a Spanish command rule replaced them
    search_route: Future[Any] | None = None  # the search router, started early
    source: str = "voice"  # "phone": the Ask Antigua shortcut (phone_http.py)
    # (reply) -> None, in a thread once the model has answered
    after_reply: Callable[[str], None] | None = None
    started: float = field(default_factory=time.time)


# ── Interrupting a reply ─────────────────────────────────────────────────────

_stop = {"epoch": 0}


def stop_epoch() -> int:
    """Return the stop counter; a reply that saw another value was interrupted."""
    return _stop["epoch"]


def request_stop() -> None:
    """Stop the reply being spoken (the wake word, antigua/stop)."""
    _stop["epoch"] += 1
    log.info("Reply interrupted — stopping playback publishing")


# ── Building replies ─────────────────────────────────────────────────────────

reply_observers: list[Callable[[Turn, str], None]] = []
"""Called with every reply built; ``pipeline`` notes the people it names."""


def resp(
    t: Turn,
    reply: str,
    wav_path: str | None,
    action: str | None = None,
    llm_time: float = 0,
    **extra: object,
) -> Response:
    """Build a turn's response around audio that already exists.

    Args:
        t: The turn.
        reply: What she says (empty for none).
        wav_path: The audio to play, or None when it streams separately.
        action: A tag for what the reply did, read by logs and the server.
        llm_time: Seconds the model took, when it answered.
        **extra: Further response fields (expects_reply, streaming, cards...).

    Returns:
        The response.
    """
    return _response(t, reply, wav_path, action, {"llm_time": llm_time, **extra})


def _response(
    t: Turn,
    reply: str,
    wav_path: str | None,
    action: str | None,
    extra: Mapping[str, object],
) -> Response:
    """Build a response; :func:`resp` and the reply builders share this.

    Args:
        t: The turn.
        reply: What she says.
        wav_path: The audio, or None.
        action: The action tag, or None.
        extra: Further response fields (llm_time among them, when the model answered).

    Returns:
        The response.
    """
    for observe in reply_observers:
        observe(t, reply)
    response: Response = {
        "transcript": t.transcript,
        "response": reply,
        "audio_file": wav_path,
        "stt_time": t.stt_time,
        "llm_time": 0,
        "tts_time": 0,
        "conversation_id": t.conversation_id,
    }
    if action:
        response["action"] = action
    response.update(extra)
    return response


def dismiss(t: Turn, *, cue: bool = True) -> Response:
    """End the turn without a word.

    The chat-end cue tells someone who did mean it that she gave up; a VAD
    follow-up ends with no sound at all.

    Args:
        t: The turn.
        cue: Play the chat-end cue.

    Returns:
        A response that ends the conversation.
    """
    wav = B.static_audio_dir / "chat_end.wav" if cue and B.static_audio_dir else None
    return _response(
        t, "", str(wav) if wav and wav.exists() else "", None, {"end_conversation": True}
    )


def speak(
    t: Turn,
    reply: str,
    action: str | None = None,
    static_name: str | None = None,
    say_lang: str | None = None,
    **extra: object,
) -> Response:
    """Say a reply: synthesize it (or reuse a static WAV) and build the response.

    On a Spanish turn the skill's English reply is spoken in Spanish.

    Args:
        t: The turn.
        reply: What she says.
        action: A tag for what the reply did.
        static_name: A pre-generated WAV under the static audio dir to use
            instead of synthesizing, when the active voice has no own sound.
        say_lang: The reply is already in this language (a skill with its own
            Spanish), so it is spoken as is, whatever the turn's language.
        **extra: Further response fields.

    Returns:
        The response.
    """
    said = _voice(t, reply, static_name, say_lang)
    return _response(t, said.text, said.wav_path, action, _streaming(said, extra))


def speak_confirmed(t: Turn, reply: str) -> Response:
    """Say a reply that confirms a change, with the confirmation jingle after it.

    A long reply streams a chunk at a time and goes without the jingle.

    Args:
        t: The turn.
        reply: What she says.

    Returns:
        The response.
    """
    said = _voice(t, reply, None, None)
    wav_path = said.wav_path
    if wav_path and not said.streamed:
        wav_path = attach_confirm_sound(wav_path)
    return _response(t, said.text, wav_path, None, _streaming(said, {}))


def _streaming(said: _Said, extra: Mapping[str, object]) -> Mapping[str, object]:
    """Mark a streamed reply's response, so the server doesn't wait for one WAV.

    Args:
        said: How the reply was voiced.
        extra: The skill's further response fields.

    Returns:
        The fields, with ``streaming`` set when the reply streamed.
    """
    return {"streaming": True, **extra} if said.streamed else extra


@dataclass(frozen=True)
class _Said:
    """A reply as voiced: its final text and where its audio is."""

    text: str
    wav_path: str | None
    streamed: bool = False


def _in_turn_language(t: Turn, reply: str, say_lang: str | None) -> tuple[str, str]:
    """Return the reply to speak and its language.

    Args:
        t: The turn.
        reply: The skill's reply.
        say_lang: The language the reply is already in, if the skill chose.

    Returns:
        (text, language): an English reply on a Spanish turn comes back in
        Spanish when a template or the translator has it.
    """
    if say_lang:
        return reply, say_lang
    if t.language == "es" and reply:
        es = reply_in_spanish(reply)
        if es is None and B.translate_to_spanish is not None:
            es = B.translate_to_spanish(reply)
        if es:
            return es, "es"
    return reply, "en"


def _static_wav(name: str | None) -> str | None:
    """Return a pre-generated WAV's path, if one fits the active voice.

    The static WAVs are the built-in Kokoro voice: a pack with its own sound
    (a cloned voice) says the line itself, so a TV confirmation doesn't come
    out in another voice. Cached after the first time, so it stays instant.

    Args:
        name: The file under the static audio dir.

    Returns:
        Its path, or None to synthesize instead.
    """
    if not name or not B.static_audio_dir or voices.active().sound:
        return None
    path = B.static_audio_dir / name
    return str(path) if path.exists() else None


def _voice(t: Turn, reply: str, static_name: str | None, say_lang: str | None) -> _Said:
    """Turn a reply into audio: a static WAV, one synthesis, or a stream.

    Args:
        t: The turn.
        reply: The skill's reply.
        static_name: A static WAV to prefer (English only).
        say_lang: See :func:`speak`.

    Returns:
        What was said and where its audio is.
    """
    text, lang = _in_turn_language(t, reply, say_lang)
    wav_path = _static_wav(static_name) if lang == "en" else None
    if wav_path is not None:
        return _Said(text, wav_path)
    if not t.quiet and len(speech_chunks(text)) > 1:
        publish_audio(t, text, lang)
        return _Said(text, None, streamed=True)
    with turn_timing.timed("tts"):
        return _Said(text, B.synthesize(text, lang=lang))


def ask(
    t: Turn,
    reply: str,
    action: str | None = None,
    say_lang: str | None = None,
    **extra: object,
) -> Response:
    """Speak a question that a pending handler is waiting to answer.

    ``expects_reply`` tells the mic to take the answer without the wake word.
    It is set only on these fixed skill questions, never on LLM text, which
    can end in "?" without anything waiting for the reply.

    Args:
        t: The turn.
        reply: The question.
        action: A tag for what the reply did.
        say_lang: See :func:`speak`.
        **extra: Further response fields.

    Returns:
        The response.
    """
    said = _voice(t, reply, None, say_lang)
    return _response(
        t, said.text, said.wav_path, action, _streaming(said, {**extra, "expects_reply": True})
    )


def asks(reply: str) -> bool:
    """Tell whether a fixed reply is a question (for handlers whose replies sometimes are).

    Args:
        reply: The reply text.

    Returns:
        True when it ends in a question mark.
    """
    return reply.rstrip().endswith("?")


# ── Long replies, a chunk at a time ──────────────────────────────────────────

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_LONG_REPLY_CHARS = 160  # shorter replies synthesize whole in well under a second
_FIRST_CHUNK_CHARS = 40  # ~3s of speech: long enough to cover the next chunk's synthesis
_CHUNK_CHARS = 300


def speech_chunks(text: str) -> list[str]:
    """Split a long fixed reply for TTS.

    A short first chunk lets audio start in about half a second (a recipe
    intro took 5.3 s whole), then sentence-aligned chunks stay big enough to
    keep prosody continuous. Each chunk synthesizes faster than the one before
    it plays, so the Pi's play queue doesn't run dry and send antigua/done
    mid-reply.

    Args:
        text: The reply.

    Returns:
        The chunks, in order; one chunk for a short reply.
    """
    if len(text) <= _LONG_REPLY_CHARS:
        return [text]
    sentences = _SENTENCE_SPLIT_RE.split(text.strip())
    chunks: list[str] = []
    cur = ""
    for sentence in sentences:
        limit = _FIRST_CHUNK_CHARS if not chunks else _CHUNK_CHARS
        if cur and (len(cur) >= limit if not chunks else len(cur) + len(sentence) > limit):
            chunks.append(cur)
            cur = sentence
        else:
            cur = f"{cur} {sentence}" if cur else sentence
    if cur:
        chunks.append(cur)
    return chunks


def publish_audio(t: Turn, text: str, lang: str | None = None) -> None:
    """Speak ``text`` now, ahead of the turn's response, a chunk at a time.

    Stops between chunks if the reply is interrupted (:func:`request_stop`).

    Args:
        t: The turn; nothing plays on a quiet one.
        text: What to say.
        lang: The language to speak in; the turn's when None.
    """
    epoch = stop_epoch()
    for chunk in speech_chunks(text):
        if stop_epoch() != epoch:
            return
        with turn_timing.timed("tts"):
            wav_path = B.synthesize(chunk, lang=lang or t.language)
        if wav_path and not t.quiet:
            settings.mqtt_publish(
                t.play_topic, {"audio_url": f"{B.audio_url_base()}/audio/{Path(wav_path).name}"}
            )
            turn_timing.audio_out()


def attach_confirm_sound(wav_path: str) -> str:
    """Append the confirmation jingle to a synthesized speech WAV.

    The combined file is cached next to the original. Any problem leaves the
    speech as it was: a missing jingle never costs the reply.

    Args:
        wav_path: The speech.

    Returns:
        The path of the speech with the jingle, or ``wav_path`` unchanged.
    """
    if not wav_path or not B.static_audio_dir:
        return wav_path
    try:
        return audio_jingle.append(Path(wav_path), B.static_audio_dir) or wav_path
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        log.debug("Could not attach confirm sound to %s: %s", wav_path, exc)
        return wav_path
