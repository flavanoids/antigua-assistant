"""Speech to text for both servers (server.yaml whisper:).

The primary transcribes on the GPU (whisper.cpp's whisper-server,
large-v3-turbo) in the conversation's language, while a small multilingual
model on the CPU identifies the language alongside, so an English turn costs
no extra time; only a turn in the other language is transcribed again.
faster-whisper on the CPU is the fallback, re-hears with hotwords (the GPU
server has none), and gives a second opinion over music. The backup has no
GPU server: it is the CPU path alone, with noise filtering.

English and Spanish only: Spanish needs clear evidence, since a wrong flip
answers an English command in Spanish.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import requests

from .intents.transcript import strip_wake_prefix
from .lazy_model import LazyModel
from .spanish import looks_spanish

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

log = logging.getLogger("antigua_core")

_GPU_TIMEOUT_S = 10
_CONFIDENCE = 0.9  # faster-whisper and whisper-server give no usable score; any text gets this
_KEEPER_EVERY_S = 60
# large-v3-turbo writes dialogue dashes ("- Pause.") and sound tags
# ("*whistling*", "[music]") that no skill parser expects.
_NON_SPEECH = re.compile(r"\*[^*]*\*|\[[^\]]*\]|\([^)]*\)|^\s*-\s*|(?<=\s)-\s+")
# Whisper's stock outros for noise it can't place (it was trained on subtitles):
# tiny turned a clatter into "Thanks for watching!" and the model answered it.
_PHANTOM = re.compile(
    r"^\W*(thanks? (you )?for watching|see (ya|you)( next time)?|"
    r"(please )?(like and )?subscribe|bye( bye)?)\W*$",
    re.IGNORECASE,
)
# A segment that's both likely silence and a low-confidence guess is noise.
_NOISE_NO_SPEECH = 0.3
_NOISE_LOGPROB = -1.0
# Near a tie in the GPU's second look (an English "Alexa" in front of
# Spanish scored es 0.48, en 0.49), or it heard neither: try Spanish.
_SECOND_LOOK_ES = 0.3
_SECOND_LOOK_EN = 0.5


@dataclass(frozen=True)
class SttSettings:
    """How a server transcribes.

    Attributes:
        language: faster-whisper's language on the CPU path.
        prompt: An initial prompt (names, words to expect).
        model: The CPU model (small.en).
        beam: Beam size on the CPU path.
        gpu_url: whisper-server's /inference; "" for CPU only.
        careful_model: The second-opinion model (medium.en); "" for none.
        careful_idle_s: Unload it after this long without music; 0 keeps it.
        detect_language: Identify English or Spanish alongside the GPU pass.
        lang_id_model: The small multilingual model that does it.
        lang_id_wait_s: How long to wait for it after the GPU pass.
        spanish_min_prob: How sure the language ID must be to call it Spanish.
        spanish_min_words: How long a clip must be to trust the language ID alone.
        drop_noise: Drop near-silent guesses and subtitle phantoms (the backup).
    """

    language: str = "en"
    prompt: str = ""
    model: str = "small.en"
    beam: int = 1
    gpu_url: str = ""
    careful_model: str = ""
    careful_idle_s: int = 600
    detect_language: bool = False
    lang_id_model: str = "base"
    lang_id_wait_s: float = 0.3
    spanish_min_prob: float = 0.85
    spanish_min_words: int = 3
    drop_noise: bool = False

    @classmethod
    def from_config(cls, whisper: dict[str, Any]) -> SttSettings:
        """The primary's settings from server.yaml's whisper: block."""
        return cls(
            language=whisper.get("language", "en"),
            prompt=whisper.get("prompt", ""),
            model=whisper.get("fw_model", "small.en"),
            beam=int(whisper.get("beam_size", 1)),
            gpu_url=whisper.get("gpu_url", ""),
            careful_model=whisper.get("fw_model_careful", "medium.en"),
            careful_idle_s=int(whisper.get("careful_idle_s", 600)),
            detect_language=bool(whisper.get("detect_language", True)),
            lang_id_model=whisper.get("lang_id_model", "base"),
            lang_id_wait_s=float(whisper.get("lang_id_wait_s", 0.3)),
            spanish_min_prob=float(whisper.get("spanish_min_prob", 0.85)),
            spanish_min_words=int(whisper.get("spanish_min_words", 3)),
        )


class _Segment(Protocol):
    text: str
    no_speech_prob: float
    avg_logprob: float


class _WhisperModel(Protocol):
    """The parts of faster_whisper.WhisperModel used here (it ships no types)."""

    def transcribe(self, audio: str, **options: object) -> tuple[Iterable[_Segment], object]:
        """Segments of speech, and info about the clip."""

    def detect_language(self, audio: object) -> tuple[str, float, list[tuple[str, float]]]:
        """(language, probability, every language's probability)."""


def _cpu_model(name: str, threads: int = 0) -> Callable[[], _WhisperModel]:
    def load() -> _WhisperModel:
        from faster_whisper import WhisperModel

        model: _WhisperModel = WhisperModel(
            name, device="cpu", compute_type="int8", cpu_threads=threads
        )
        return model

    return load


class Transcriber:
    """One server's speech to text; models load on first use."""

    def __init__(self, settings: SttSettings) -> None:
        """Set up the models (nothing loads yet).

        Args:
            settings: How this server transcribes.
        """
        self.settings = settings
        self._cpu = LazyModel(
            f"faster-whisper {settings.model} (CPU, int8)", _cpu_model(settings.model)
        )
        self._lang_id = LazyModel(
            f"faster-whisper {settings.lang_id_model} (language ID)",
            _cpu_model(settings.lang_id_model, threads=4),
        )
        self._lang_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lang-id")
        self._careful = (
            LazyModel(
                f"faster-whisper {settings.careful_model} (second opinion)",
                _cpu_model(settings.careful_model),
                idle_s=settings.careful_idle_s or None,
            )
            if settings.careful_model
            else None
        )

    # ── what the servers call ──────────────────────────────────────────────

    def transcribe(
        self, audio_path: str, hotwords: str | None = None, prefer: str | None = None
    ) -> dict[str, Any]:
        """A clip's words, and on the GPU path its language.

        Args:
            audio_path: The WAV.
            hotwords: Words to listen for (re-hearing); forces the CPU path.
            prefer: The conversation's language ("es" keeps Spanish first).

        Returns:
            {"text", "confidence", "time_s"} plus "language" (and "lang_probs") from the GPU path.
        """
        if self.settings.gpu_url and not hotwords:
            try:
                return self._transcribe_gpu(audio_path, prefer)
            except Exception:  # any GPU server failure falls back to the CPU
                log.warning("GPU STT failed, using CPU", exc_info=True)
        return self._transcribe_cpu(audio_path, hotwords)

    @property
    def can_be_careful(self) -> bool:
        """Whether there's a second-opinion model."""
        return self._careful is not None

    def transcribe_careful(self, audio_path: str) -> dict[str, Any]:
        """The second opinion over music (pipeline._second_opinion).

        Args:
            audio_path: The WAV.

        Returns:
            {"text", "time_s"}.

        Raises:
            RuntimeError: There is no second-opinion model.
        """
        if self._careful is None:
            msg = "no careful model configured"
            raise RuntimeError(msg)
        started = time.time()
        segments, _ = self._careful.get().transcribe(
            audio_path,
            language=self.settings.language,
            beam_size=self.settings.beam,
            temperature=0.0,
        )
        text = " ".join(s.text for s in segments).strip()
        return {"text": text, "time_s": round(time.time() - started, 2)}

    def warm(self) -> None:
        """Load the CPU model (and the language ID) now: the first turn paid ~3 s otherwise."""
        self._cpu.warm()
        if self.settings.detect_language:
            self._lang_id.warm()

    def unload(self) -> None:
        """Free the CPU model (the backup standing down)."""
        self._cpu.unload()

    def keep_careful(self, music_playing: Callable[[], bool]) -> None:
        """Hold the second-opinion model only while it can be asked for (run in a thread).

        It only runs while music plays: loaded when music starts, so that
        turn pays nothing, and unloaded careful_idle_s after it stops. With
        no idle time it's loaded once and kept.

        Args:
            music_playing: Whether music is playing now.
        """
        if self._careful is None:
            return
        if not self._careful.idle_s:
            self._careful.warm()
            return
        while True:
            try:
                if music_playing():
                    self._careful.warm()
                else:
                    self._careful.sweep()
            except Exception:  # a failed check must not end the keeper
                log.debug("careful keeper failed", exc_info=True)
            time.sleep(_KEEPER_EVERY_S)

    # ── CPU ────────────────────────────────────────────────────────────────

    def _transcribe_cpu(self, audio_path: str, hotwords: str | None) -> dict[str, Any]:
        started = time.time()
        segments, _ = self._cpu.get().transcribe(
            audio_path,
            language=self.settings.language,
            initial_prompt=self.settings.prompt or None,
            hotwords=hotwords,
            beam_size=self.settings.beam,
            # No temperature fallback: on music-soaked audio it retried into
            # 7 s hallucinations ("Play it, play it, play it, ...").
            temperature=0.0,
        )
        if self.settings.drop_noise:
            segments = [
                s
                for s in segments
                if not (s.no_speech_prob > _NOISE_NO_SPEECH and s.avg_logprob < _NOISE_LOGPROB)
            ]
        text = " ".join(s.text for s in segments).strip()
        if self.settings.drop_noise and _PHANTOM.match(text):
            log.info("STT dropped phantom %r", text)
            text = ""
        return {
            "text": text,
            "confidence": _CONFIDENCE if text else 0.0,
            "time_s": round(time.time() - started, 2),
        }

    # ── GPU, with language ID ──────────────────────────────────────────────

    def _whisper_gpu(
        self, audio_path: str, language: str, *, probs: bool = True
    ) -> tuple[str, dict[str, float]]:
        # verbose_json is what costs the extra encoder pass (language detection)
        with Path(audio_path).open("rb") as f:
            r = requests.post(
                self.settings.gpu_url,
                files={"file": f},
                timeout=_GPU_TIMEOUT_S,
                data={
                    "response_format": "verbose_json" if probs else "json",
                    "temperature": "0.0",
                    "language": language,
                },
            )
        r.raise_for_status()
        d = r.json()
        return " ".join(_NON_SPEECH.sub(" ", d.get("text", "")).split()), d.get(
            "language_probabilities"
        ) or {}

    def _detect_language(self, audio_path: str) -> dict[str, float]:
        from faster_whisper.audio import decode_audio

        audio = decode_audio(audio_path, sampling_rate=16000)
        return dict(self._lang_id.get().detect_language(audio)[2])

    def _transcribe_gpu(self, audio_path: str, prefer: str | None) -> dict[str, Any]:
        """English or Spanish, the GPU transcribing and the CPU identifying.

        Whisper's own detection (verbose_json) would be a
        second GPU encoder pass on every turn (+0.29 s), and "auto" would risk a
        Turkish transcript of a garbled clip.
        """
        started = time.time()
        s = self.settings
        first = "es" if prefer == "es" else "en"
        job = (
            self._lang_pool.submit(self._detect_language, audio_path) if s.detect_language else None
        )
        text, _ = self._whisper_gpu(audio_path, first, probs=False)
        probs: dict[str, float] = {}
        lang = first
        if job is not None:
            try:
                probs = job.result(timeout=s.lang_id_wait_s)
            except TimeoutError:  # slow: decide on the transcript alone
                log.info("Language ID gave no answer in time")
            except Exception:  # failed: the same, but worth a look
                log.info("Language ID failed", exc_info=True)
            lang = pick_language(probs, text, prefer, s.spanish_min_prob, s.spanish_min_words)
            if lang != first:
                text, _ = self._whisper_gpu(audio_path, lang, probs=False)
            elif first == "en" and probs and probs.get("en", 0.0) < s.spanish_min_prob:
                lang, text = self._second_look(audio_path, probs, text)
        out: dict[str, Any] = {
            "text": text,
            "language": lang,
            "confidence": _CONFIDENCE if text else 0.0,
            "time_s": round(time.time() - started, 2),
        }
        if probs:
            out["lang_probs"] = {k: round(probs.get(k, 0.0), 2) for k in ("en", "es")}
            log.info(
                "Language: %s (es %.2f, en %.2f, %s first)",
                lang,
                probs.get("es", 0.0),
                probs.get("en", 0.0),
                first,
            )
        return out

    def _second_look(self, audio_path: str, probs: dict[str, float], text: str) -> tuple[str, str]:
        """Ask the GPU model when the CPU one is unsure.

        The CPU model was unsure (short Spanish questions scored es 0.37, en
        0.08 and were answered in English, 2026-12-05): ask the GPU model, which
        named the household's turns right, in the language it hears (+1 pass,
        uncertain turns only).
        """
        lang = "en"
        heard, gpu = self._whisper_gpu(audio_path, "auto")
        if gpu_says_spanish(gpu):
            lang, text = "es", heard
        elif gpu.get("es", 0.0) >= _SECOND_LOOK_ES or (
            gpu.get("en", 0.0) < _SECOND_LOOK_EN and probs.get("es", 0.0) > probs.get("en", 0.0)
        ):
            # Spanish if a Spanish transcript reads as Spanish.
            heard, _ = self._whisper_gpu(audio_path, "es", probs=False)
            if looks_spanish(strip_wake_prefix(heard)):
                lang, text = "es", heard
        top = max(gpu, key=lambda k: gpu[k], default="?")
        log.info(
            "Language second look: es %.2f, en %.2f, top %s -> %s",
            gpu.get("es", 0.0),
            gpu.get("en", 0.0),
            top,
            lang,
        )
        return lang, text


def pick_language(
    probs: dict[str, float],
    text: str,
    prefer: str | None = None,
    min_prob: float = 0.85,
    min_words: int = 3,
) -> str:
    """Decide whether a clip is Spanish or English.

    Spanish needs clear evidence: a confident several-word clip, or a
    transcript in Spanish words (Whisper forced to English still writes
    "Apaga las luces de la sala"). Anything else, Turkish included, is
    English. A conversation already in Spanish stays Spanish unless the clip
    is clearly English.

    Args:
        probs: The language ID's probabilities ({} when it didn't answer in time).
        text: The transcript so far.
        prefer: The conversation's language, if it has one.
        min_prob: How sure the language ID must be.
        min_words: How long a clip must be to trust the language ID alone.

    Returns:
        "es" or "en".
    """
    p_es, p_en = probs.get("es", 0.0), probs.get("en", 0.0)
    if prefer == "es":
        return "en" if p_en >= min_prob and p_en > p_es else "es"
    if p_es > p_en and p_es >= min_prob and len(text.split()) >= min_words:
        return "es"
    if p_en < min_prob and looks_spanish(text):
        return "es"
    return "en"


def gpu_says_spanish(probs: dict[str, float], min_prob: float = 0.5) -> bool:
    """Tell whether the GPU Whisper's own probabilities put Spanish first.

    Args:
        probs: Its language probabilities ({} if it gave none).
        min_prob: How sure it must be.

    Returns:
        True when Spanish is first and at least ``min_prob``.
    """
    p_es = probs.get("es", 0.0)
    return p_es >= min_prob and p_es >= max(probs.values(), default=0.0)
