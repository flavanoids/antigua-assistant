"""Voicing a streamed reply while the model is still writing it.

A reply used to go out as its first sentence alone and then everything else
as one take once the model had finished: after a short opener that left
2-2.6 s of dead air (2026-12-06). ReplySpeaker voices the reply in order on
one worker thread instead: each chunk is made from the sentences that have
arrived, and started just early enough to be ready before the audio ahead of
it runs out, so chunks stay few and long (each take resets pitch) without
gaps. The satellite joins the chunks of a reply into one audio stream.
"""

from __future__ import annotations

import threading
import time
import wave
from collections.abc import Callable

SHORT_FIRST_WORDS = 5      # a shorter opener waits to go out with the next sentence...
SHORT_FIRST_WAIT_S = 0.8   # ...for at most this long
CHUNK_CHARS = 300          # one take stays well inside the TTS server's timeouts
SPEECH_CHARS_PER_S = 17.0  # to guess a clip's length before it's made (ZONOS ~18-20)
SYNTH_S_PER_CHAR = 0.02    # first guess at synthesis time; then measured per reply
FLUSH_MARGIN_S = 0.5       # start a chunk this long before the audio ahead would end
JOIN_S = 0.1               # the satellite's silence between chunks


def wav_seconds(path) -> float | None:
    """A WAV file's length, or None if it can't be read."""
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except (OSError, EOFError, wave.Error):
        return None


class ReplySpeaker:
    """Voice a reply sentence by sentence as the model writes it.

    say(text, stage) synthesizes and publishes one chunk and returns the wav
    path (or None). add() sentences, then join(). stages and first_audio_at
    are read after join() by the turn's own thread, whose turn_timing clock
    this worker can't see.
    """

    def __init__(self, say: Callable[[str, str], str | None], stopped: Callable[[], bool] = lambda: False):
        self._say, self._stopped = say, stopped
        self._cv = threading.Condition()
        self._pending: list[str] = []
        self._closed = False
        self._first_at: float | None = None
        self._ahead_until = 0.0
        self._s_per_char = SYNTH_S_PER_CHAR
        self.chunks: list[str] = []
        self.stages: dict[str, float] = {}
        self.first_audio_at: float | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="reply-speaker")
        self._thread.start()

    def add(self, sentence: str) -> None:
        """Queue one sentence of the reply."""
        with self._cv:
            self._pending.append(sentence)
            if self._first_at is None:
                self._first_at = time.monotonic()
            self._cv.notify()

    def join(self) -> None:
        """No more sentences: voice what's left and wait for it."""
        with self._cv:
            self._closed = True
            self._cv.notify()
        self._thread.join()

    def _wait_s(self, now: float) -> float | None:
        """0 when the pending sentences should go now, else how long to wait
        (None: until something changes)."""
        if not self._pending:
            return None
        text = " ".join(self._pending)
        if self._closed or len(text) >= CHUNK_CHARS:
            return 0.0
        if not self.chunks:   # the first chunk goes at once, unless it's a bare "Sure."
            if len(self._pending) > 1 or len(text.split()) >= SHORT_FIRST_WORDS:
                return 0.0
            return max(0.0, self._first_at + SHORT_FIRST_WAIT_S - now)
        need = 0.15 + len(text) * self._s_per_char + FLUSH_MARGIN_S
        return max(0.0, (self._ahead_until - now) - need)

    def _take(self) -> str:
        """The next chunk: whole sentences, at least one, under CHUNK_CHARS.
        The first chunk is one sentence, or a short opener and one more."""
        n, size = 0, 0
        for s in self._pending:
            if n and size + len(s) + 1 > CHUNK_CHARS:
                break
            if n and not self.chunks and len(" ".join(self._pending[:n]).split()) >= SHORT_FIRST_WORDS:
                break
            n, size = n + 1, size + len(s) + 1
        text = " ".join(self._pending[:n])
        del self._pending[:n]
        return text

    def _next(self) -> str | None:
        """Block until a chunk is due; None when the reply is over or stopped."""
        with self._cv:
            while True:
                if self._stopped() or (self._closed and not self._pending):
                    return None
                wait = self._wait_s(time.monotonic())
                if wait == 0.0:
                    return self._take()
                self._cv.wait(timeout=wait if wait is not None else 0.25)

    def _run(self) -> None:
        while (text := self._next()) is not None:
            stage = "tts_first" if not self.chunks else "tts_rest"
            self.chunks.append(text)
            t0 = time.monotonic()
            path = self._say(text, stage)
            took = time.monotonic() - t0
            self.stages[stage] = self.stages.get(stage, 0.0) + took
            if not path:
                continue
            if self.first_audio_at is None:
                self.first_audio_at = time.perf_counter()
            self._s_per_char = max(self._s_per_char, took / max(len(text), 1))
            secs = wav_seconds(path) or len(text) / SPEECH_CHARS_PER_S
            self._ahead_until = max(self._ahead_until, time.monotonic()) + secs + JOIN_S
