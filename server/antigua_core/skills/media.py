"""Music, podcasts and ambient sounds through Music Assistant (``turn.B.music``).

``turn.B.music`` is None where no Music Assistant token is set; every
handler then says so instead of failing.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from antigua_core import ambient, podcast, turn, turn_timing
from antigua_core.conversation_state import ExpiringMap
from antigua_core.intents.transcript import correct_transcript, strip_wake_prefix
from antigua_core.music import MusicError
from antigua_core.music_intents import MusicIntent, parse_correction, parse_music
from antigua_core.spanish import to_english_command

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import date

log = logging.getLogger("antigua_core")

# "Want Friday's episode?" waiting for its yes: conv -> {episode, speaker, today, expires}.
_pending_podcast = ExpiringMap("pending_podcast")
_ANSWER_WINDOW_S = 60
_HOUR_MINUTES = 60
_HALF_HOUR_MINUTES = 30
_CANT_REACH = "I couldn't reach the music server."


def _rehear_fn(t: turn.Turn) -> Callable[[list[str]], str] | None:
    """STT again on this turn's audio, biased toward the given names (artists, albums)."""
    audio_path = t.audio_path
    if not audio_path:
        return None

    def rehear(hints: list[str]) -> str:
        heard = turn.B.transcribe(audio_path, hotwords=", ".join(hints))["text"]
        text = strip_wake_prefix(correct_transcript(heard))
        return to_english_command(text) or text  # "pon música de X" -> "play X"

    return rehear


def handle_music(t: turn.Turn, intent: MusicIntent | None = None) -> turn.Response | None:
    """Play, pause, skip, or change the volume of the music.

    Args:
        t: The turn.
        intent: What to do, when another skill already knows (volume, mute);
            parsed from the turn otherwise.

    Returns:
        The reply (silent for transport controls), or None when the request
        isn't music.
    """
    intent = intent or parse_music(t.transcript)
    if intent is None:
        return None
    if turn.B.music is None:
        return turn.speak(t, "I can't play music right now.")
    reply = turn.B.music.handle(intent, rehear=_rehear_fn(t))
    log.info(
        "Music: %s/%s %r -> %r", intent.kind, intent.action, intent.query or intent.artist, reply
    )
    action = f"music_{intent.action}"
    if not reply:
        return turn.resp(t, "", None, action=action)  # transport controls are silent
    asks = turn.asks(reply)  # "Want me to play one?"
    return turn.speak(
        t,
        reply,
        action=action,
        expects_reply=asks,
        starts_playback=intent.kind == "play" and not asks,
    )


def handle_music_fallback(t: turn.Turn) -> turn.Response | None:
    """Ask the model to restate a request no music pattern knew, and play that.

    Args:
        t: The turn.

    Returns:
        The reply, or None when it isn't music (or there is no router).
    """
    if turn.B.music is None or turn.B.route_music_with_llm is None:
        return None
    with turn_timing.timed("music_router"):
        command = turn.B.route_music_with_llm(t.transcript)
    intent = parse_music(command) if command else None
    log.info(
        "Music router: %r -> %r (%s)",
        t.transcript,
        command,
        f"{intent.kind}/{intent.action}" if intent else "not music",
    )
    if intent is None:
        return None
    return handle_music(t, intent)


def handle_music_correction(t: turn.Turn) -> turn.Response | None:
    """Correct what was just played ("the other one", "the original", "no, the one by Adele").

    Args:
        t: The turn.

    Returns:
        The reply, or None unless music was just started by name.
    """
    if turn.B.music is None or not t.transcript:
        return None
    cor = parse_correction(t.transcript)
    if cor is None or not turn.B.music.correctable():
        return None
    reply = turn.B.music.correct(cor)
    log.info("Music: correction %s %r -> %r", cor.kind, cor.artist or cor.type, reply)
    return turn.speak(t, reply, action=f"music_correct_{cor.kind}")


def _play_podcast(
    t: turn.Turn, ep: podcast.Episode, speaker: str | None, now: date, lead: str = ""
) -> turn.Response:
    try:
        where = turn.B.music.play_url(ep.url, speaker, title=ep.show or ep.title)
    except MusicError as e:
        log.warning("Podcast: play failed: %s", e)
        return turn.speak(t, _CANT_REACH)
    return turn.speak(
        t, podcast.playing_reply(ep, now, where, lead), action="podcast_play", starts_playback=True
    )


def handle_podcast(t: turn.Turn) -> turn.Response | None:
    """Play a podcast's newest episode, or offer the last one when today's isn't out.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    req = podcast.parse_podcast(t.transcript)
    if req is None:
        return None
    if turn.B.music is None:
        return turn.speak(t, "I can't play podcasts right now.")
    now = podcast.today()
    try:
        _, choice = podcast.pick(req, now)
    except Exception:  # a feed that won't load never fails the turn
        log.warning("Podcast: fetching %s episodes failed", req.show, exc_info=True)
        return turn.speak(t, "I couldn't get the podcast right now.")
    log.info(
        "Podcast %s: %r -> %s ask=%s",
        req.show,
        t.transcript,
        choice.episode and choice.episode.url,
        choice.ask,
    )
    if choice.episode is None:
        return turn.speak(t, choice.reply)
    if choice.ask:
        _pending_podcast[t.conversation_id] = {
            "episode": choice.episode,
            "speaker": req.speaker,
            "today": now,
            "expires": time.time() + _ANSWER_WINDOW_S,
        }
        return turn.ask(t, choice.reply)
    return _play_podcast(t, choice.episode, req.speaker, now, choice.reply)


def handle_pending_podcast(t: turn.Turn) -> turn.Response | None:
    """Take this turn as the yes or no to an offered episode, if it is one.

    Args:
        t: The turn.

    Returns:
        The reply, or None (route the turn) when nothing is waiting or this
        isn't a yes or no.
    """
    pending = _pending_podcast.pop(t.conversation_id, None)
    if not (isinstance(pending, dict) and time.time() < pending["expires"] and t.transcript):
        return None
    yes = podcast.answer(t.transcript)
    if yes is None:
        return None
    if not yes:
        return turn.speak(t, "Okay.")
    return _play_podcast(t, pending["episode"], pending["speaker"], pending["today"])


def _spoken_secs(secs: float) -> str:
    """Say a sleep timer's length: "an hour", "an hour and a half", "45 minutes"."""
    mins = round(secs / 60)
    if mins % _HOUR_MINUTES == 0:
        h = mins // _HOUR_MINUTES
        return "an hour" if h == 1 else f"{h} hours"
    if mins > _HOUR_MINUTES and mins % _HALF_HOUR_MINUTES == 0:
        hours = mins // _HOUR_MINUTES
        return f"{hours} and a half hours" if hours > 1 else "an hour and a half"
    return f"{mins} minutes"


def handle_ambient(t: turn.Turn) -> turn.Response | None:
    """Play rain, brown noise and the other ambient sounds, or say which there are.

    Args:
        t: The turn.

    Returns:
        The reply, or None when the request isn't one.
    """
    req = ambient.parse(t.transcript)
    if req is None:
        return None
    have = ambient.available()
    if req.kind == "list":
        if not have:
            return turn.speak(t, "I don't have any ambient sounds downloaded yet.")
        return turn.speak(
            t,
            f"I can play {ambient.spoken_list(have)}. "
            f"Just say, for example, play {have[0].title.lower()} sounds.",
        )
    if turn.B.music is None:
        return turn.speak(t, "I can't play sounds right now.")
    if req.kind == "stop":
        return handle_music(t, MusicIntent("control", "pause"))
    return _play_ambient(t, req, have)


def _play_ambient(
    t: turn.Turn, req: ambient.AmbientRequest, have: list[ambient.Sound]
) -> turn.Response:
    """Stream one ambient sound, with its sleep timer when one was asked for."""
    sound = ambient.catalog()[req.key]
    if ambient.file_for(req.key) is None:
        others = f" I do have {ambient.spoken_list(have[:4])}." if have else ""
        return turn.speak(t, f"I don't have {sound.label.lower()} downloaded yet.{others}")
    try:
        where = turn.B.music.play_url(
            ambient.stream_url(req.key), req.speaker, title=sound.label, rewind=False
        )
        if req.seconds:
            turn.B.music.sleep_in(req.seconds, req.speaker)
    except MusicError as e:
        log.warning("Ambient: play failed: %s", e)
        return turn.speak(t, _CANT_REACH)
    until = f" for {_spoken_secs(req.seconds)}" if req.seconds else ""
    log.info("Ambient: %s%s%s", req.key, where, until)
    return turn.speak(
        t, f"{sound.label}{where}{until}.", action="ambient_play", starts_playback=True
    )
