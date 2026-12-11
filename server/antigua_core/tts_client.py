"""Speech for both servers: text in, a cached WAV file out.

Replies are cached by what was said, in whose voice and tone (and, on the
primary, with which learned name pronunciations), so a repeated answer
plays at once. The servers differ only in settings: where the TTS servers
are, how long to wait (the backup's runs on CPU), the speaking speed, and
whether to use and grow the learned pronunciations (pronounce.py).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import unquote

import requests

from . import pronounce, voices
from .tts_text import clean_for_tts

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger("antigua_core")

CACHE_TTL_S = 7 * 86400  # a cached reply older than this is made again
CACHE_MAX_BYTES = (
    200 * 1024 * 1024
)  # past this the least recently used go first (server_common.prune_audio)


@dataclass(frozen=True)
class TtsClient:
    """One server's way to its TTS servers.

    Attributes:
        out_dir: Where the WAVs go (served by GET /audio/).
        urls: The TTS servers' /tts, tried in order until one answers.
        timeout: Seconds to wait (or (connect, read)).
        speed: Speaking speed to ask for; None for the server's own.
        learn_names: Send learned pronunciations, and learn the names the server had to guess.
    """

    out_dir: Path
    urls: tuple[str, ...]
    timeout: float | tuple[float, float]
    speed: float | None = None
    learn_names: bool = False
    session: requests.Session = field(default_factory=requests.Session, compare=False, repr=False)

    def synthesize(
        self, text: str, lang: str = "en", voice: str | None = None, tone: str | None = None
    ) -> str:
        """Speak text, from the cache when it was said the same way within a week.

        Args:
            text: What to say (cleaned for speech here).
            lang: "en" or "es".
            voice: A voice pack id (voices.py); default the one speaking now.
            tone: chat | task | alert, used only when that pack tunes it.

        Returns:
            The WAV's path, or "" when no TTS server answered.
        """
        text = clean_for_tts(text, lang)
        voice = voice or voices.active().id
        tone = voices.tone_for(voice, tone)
        say = pronounce.get().say_for(text) if self.learn_names and lang == "en" else {}
        cache_path = self.out_dir / f"cache_{_cache_key(text, lang, voice, tone, say)}.wav"
        if cache_path.exists():
            age = time.time() - cache_path.stat().st_mtime
            if age < CACHE_TTL_S:
                log.info("TTS cache hit: %s (%.0fs since last use)", cache_path.name, age)
                os.utime(cache_path)  # mtime is last use, for the size cap
                return str(cache_path)
        payload = self._payload(text, lang, None if voice == "builtin" else voice, tone, say)
        for i, url in enumerate(self.urls):
            if i:
                log.warning("TTS failed, falling back to %s", url)
            if self._fetch(url, payload, cache_path):
                return str(cache_path)
        return ""

    def _payload(
        self, text: str, lang: str, voice: str | None, tone: str | None, say: dict[str, str]
    ) -> dict[str, object]:
        payload: dict[str, object] = {"text": text}
        optional = {
            "lang": None if lang == "en" else lang,
            "speed": self.speed,
            "say": say,
            "voice": voice,
            "tone": tone,
        }
        payload.update({k: v for k, v in optional.items() if v})
        return payload

    def _fetch(self, url: str, payload: dict[str, object], out_path: Path) -> bool:
        started = time.time()
        failure: requests.RequestException | None = None
        try:
            resp = self.session.post(url, json=payload, timeout=self.timeout)
            resp.raise_for_status()
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as exc:
            failure = exc
        if failure is not None:  # expected while a TTS host is down: a line, not a traceback
            log.error("TTS %s: %s", _describe(failure), url)
            return False
        tmp = self.out_dir / f"{uuid.uuid4().hex[:12]}.tmp"
        tmp.write_bytes(resp.content)
        tmp.replace(out_path)  # whole files only: a concurrent cache hit never reads half of one
        log.info("TTS (%s): %.2fs -> %s", url, time.time() - started, out_path.name)
        guessed = resp.headers.get("X-Names")
        if self.learn_names and guessed:
            pronounce.get().notice([unquote(n) for n in guessed.split("|")])
        return True


def _cache_key(text: str, lang: str, voice: str, tone: str | None, say: dict[str, str]) -> str:
    """Hash of everything that changes the sound; the house voice's English keys stay plain."""
    key = text if lang == "en" else f"{lang}:{text}"
    if voice != voices.default().id:
        key = f"voice:{voice}\x00{key}"
    if tone:
        key = f"tone:{tone}\x00{key}"
    if say:  # a newly learned name must not replay the old guess
        key += "\x00" + json.dumps(say, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _describe(failure: requests.RequestException) -> str:
    """A TTS failure in a few words (a connect timeout counts as unreachable)."""
    if isinstance(failure, requests.ConnectionError):
        return "unreachable"
    if isinstance(failure, requests.Timeout):
        return "timeout"
    status = failure.response.status_code if failure.response is not None else "?"
    return f"HTTP error {status}"
