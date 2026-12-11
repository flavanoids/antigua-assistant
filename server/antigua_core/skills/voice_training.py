"""Guided voice training ("train my voice", "improve voice recognition").

The trainer (voice_training.py) runs the session; this skill turns its
replies into pipeline responses. A recording step's audio is one file:
the instruction, the sentence to repeat, the countdown and the beep. The
bridge records once the Pi says it has played, and the recording comes
back through ``run_capture`` with no STT and no routing.
"""

from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from threading import Thread
from typing import Any

from antigua_core import pineda, turn, turn_timing, voice_training

log = logging.getLogger("antigua_core")

_ACTION = "voice_training"
_CARD_SECONDS = 600  # the card stays up for the whole session
_DONE_SECONDS = 25  # the summary card, then the screen goes back
_PAUSE_S = 0.25  # between the spoken parts
_BEEP_LEAD_S = 0.15  # before the start beep
_UNAVAILABLE = re.compile(
    r"\b(?:train|teach|learn|keep\s+training|remove|delete|forget|record)\s+(?:you\s+)?my\s+voice\b"
    r"|\bvoice\s+recognition\b|\blearn\s+to\s+recognize\s+me\b",
    re.IGNORECASE,
)


def _text_for(tr: voice_training.Trainer, t: turn.Turn) -> str | None:
    """The words the trainer should read, or None when it doesn't take them."""
    text = t.english or t.transcript or ""
    if t.heard and tr.active(t.conversation_id):
        # Inside a session the trainer reads Spanish answers itself, and a
        # command rule would garble them ("para" = stop, not "pause"; a name).
        text = t.heard
    if tr.handles(text, t.conversation_id):
        return text
    # A loose translation ("coach my voice") can miss what the Spanish words
    # themselves say ("entrena mi voz").
    if t.english and t.transcript and tr.handles(t.transcript, t.conversation_id):
        return t.transcript
    return None


def handle(t: turn.Turn) -> turn.Response | None:
    """Start, steer or answer a training session.

    Args:
        t: The turn.

    Returns:
        The trainer's reply, or None when the turn isn't for it.
    """
    tr = turn.B.voice_trainer
    if tr is None:
        if _UNAVAILABLE.search(t.english or t.transcript or ""):
            return turn.speak(
                t,
                "Voice training needs the main server, and it's down right now. "
                "Try again in a little while.",
                action=_ACTION,
            )
        return None
    text = _text_for(tr, t)
    if text is None:
        return None
    r = tr.text_turn(text, t.conversation_id, t.speaker, lang=t.language)
    return _reply(t, r) if r is not None else None


def run_capture(
    audio_path: str,
    conversation_id: str,
    step: str,
    *,
    woke: bool | None = None,
    play_topic: str = "antigua/play",
) -> turn.Response:
    """Score a recording the bridge made for a training step (X-Voice-Capture).

    Args:
        audio_path: The recording.
        conversation_id: The training session's conversation.
        step: The step it was recorded for.
        woke: Whether the wake word fired during it.
        play_topic: Where the reply plays.

    Returns:
        The next step, or a dismissal when the session ended.
    """
    t = turn.Turn(
        transcript="",
        conversation_id=conversation_id,
        stt_time=0.0,
        play_topic=play_topic,
        audio_path=audio_path,
    )
    if turn.B.voice_trainer is None:
        return turn.dismiss(t)
    r = turn.B.voice_trainer.capture_turn(conversation_id, step, audio_path, woke)
    if r.end and not r.say:
        return turn.dismiss(t, cue=False)
    return _reply(t, r)


def _put_card(display: pineda.PinedaClient, r: voice_training.Reply) -> None:
    try:
        if r.card is not None:
            done = r.card["step"]["stage"] == "done"
            seconds = _DONE_SECONDS if done or r.end else _CARD_SECONDS
            if display.takeover_kind() == "voice_training":
                # The same card, next step: no fresh opening on the screen.
                display.update_takeover({"voice": r.card, "seconds": seconds})
            else:
                display.show_takeover(r.card, seconds=seconds)
        elif r.clear_card and display.takeover_kind() == "voice_training":
            display.clear_takeover()
    except Exception as e:  # the screen is a nicety, the voice is the skill
        log.info("Voice training: card didn't land: %s", e, exc_info=True)


def _card(r: voice_training.Reply) -> None:
    """Show (or clear) the session's card, off the reply's path."""
    if turn.B.pineda is not None:
        Thread(target=_put_card, args=(turn.B.pineda, r), daemon=True, name="voice-card").start()


def _reply(t: turn.Turn, r: voice_training.Reply) -> turn.Response:
    """A trainer reply as a pipeline response; a recording step ends in countdown and beep."""
    _card(r)
    extra: dict[str, Any] = {"voice_train": not r.end}
    if r.window_s:
        extra["answer_window_s"] = r.window_s
    if r.end:
        extra["end_conversation"] = True
    # The trainer's words are already in the session's language: never translated.
    lang = r.lang or "en"
    if r.capture is None:
        if r.expects:
            return turn.ask(t, r.say, action=_ACTION, say_lang=lang, **extra)
        return turn.speak(t, r.say, action=_ACTION, say_lang=lang, **extra)
    countdown = voice_training.COUNTDOWNS.get(lang, voice_training.COUNTDOWN)
    with turn_timing.timed("tts"):
        parts = [turn.B.synthesize(r.say, lang=lang)]
        if r.prompt:
            parts.append(turn.B.synthesize(r.prompt, lang=r.prompt_lang))
            parts.append(turn.B.synthesize(countdown, lang=lang))
    said = r.say + (f" {r.prompt} {countdown}" if r.prompt else "")
    capture = {**r.capture, "end_cue": f"{turn.B.audio_url_base()}/audio/voice_done.wav"}
    return turn.resp(
        t, said, _join_with_beep(parts), action=_ACTION, voice_capture=capture, **extra
    )


def _read_mono(path: str, rate: int | None) -> tuple[Any, int]:
    """One file's samples as mono int16, resampled to ``rate`` when given."""
    import numpy as np
    import soundfile as sf

    data, sr = sf.read(path, dtype="int16")
    if data.ndim > 1:
        data = data.mean(axis=1).astype(np.int16)
    if rate is None or sr == rate:
        return data, sr
    from scipy import signal

    g = np.gcd(rate, sr)
    return signal.resample_poly(data, rate // g, sr // g).astype(np.int16), rate


def _join_with_beep(parts: list[str]) -> str:
    """The parts' speech, short pauses between, then the start beep (the first part on failure)."""
    try:
        import numpy as np
        import soundfile as sf

        chunks: list[Any] = []
        rate: int | None = None
        for p in parts:
            data, rate = _read_mono(p, rate)
            chunks += [data, np.zeros(int(rate * _PAUSE_S), dtype=np.int16)]
        static = turn.B.static_audio_dir
        beep = static / "voice_beep.wav" if static else None
        if rate is not None and beep is not None and beep.is_file():
            data, _ = _read_mono(str(beep), rate)
            chunks[-1] = np.zeros(int(rate * _BEEP_LEAD_S), dtype=np.int16)
            chunks.append(data)
        out = Path(parts[0]).with_name(f"vt_{uuid.uuid4().hex[:8]}.wav")
        sf.write(str(out), np.concatenate(chunks), rate, subtype="PCM_16")
        return str(out)
    except Exception as e:  # the instruction alone still plays
        log.warning("Voice training: couldn't join the countdown audio: %s", e, exc_info=True)
        return parts[0]
