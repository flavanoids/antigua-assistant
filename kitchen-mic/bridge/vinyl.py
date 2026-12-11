"""Vinyl recognition — the kitchen mic names the record on the turntable.

The reSpeaker already streams 16 kHz PCM into this bridge for the wake word.
VinylListener taps that stream: when the room has been loud and music-like for
a while and nothing else (AirPlay / Music Assistant via the Pi, the Apple TV)
is playing, it fingerprints the last 10 s with Shazam (shazamio, no key) and
publishes the song to the display's now-playing feed (`<prefix>/track`) with
source "Vinyl", so the screen shows its music videos / cover like any other
playback.

Rules (user decisions 2026-11-26):
- Every outside request (Shazam, Deezer, cover art) goes through the Proton
  SOCKS proxy. If the proxy is down the check is skipped — never the home IP.
- Primary only: the standby copy of the bridge never runs this.
- Clips stay in memory and are dropped after the check.

Cadence: nothing while quiet. A music-like stretch of LISTEN_WINDOW_S triggers
a check; misses back off 1 → 2 → 5 min. Once a song is known it re-checks
shortly after the song should end (Deezer duration), after a between-track
gap, or every SAFETY_RECHECK_S; SILENCE_STOP_S of quiet ends it.

The fingerprint step sits behind `Recogniser`, so a local matcher (Panako /
Olaf over the household's own records) can be added later without touching
the listener.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time
import unicodedata
import wave
from collections import deque
from dataclasses import dataclass

import numpy as np

log = logging.getLogger("kitchen-bridge.vinyl")

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
BYTES_PER_S = SAMPLE_RATE * SAMPLE_WIDTH

CLIP_S = 10.0             # what gets fingerprinted
BUFFER_S = 12.0           # rolling in-memory buffer
LISTEN_WINDOW_S = 15.0    # music-like this long before the first check
BACKOFF_S = (60.0, 120.0, 300.0)
QUIET_RESET_S = 60.0      # a quiet minute starts the back-off over
SILENCE_STOP_S = 60.0     # after a match: this much quiet ends the record
SAFETY_RECHECK_S = 180.0
MISS_RECHECK_S = 60.0     # a miss while a song is showing
END_GRACE_S = 12.0        # re-check this long after the expected end
GAP_MIN_S = 1.5           # a between-track gap is at least this quiet…
GAP_MAX_S = 20.0          # …and no longer than this
AFTER_GAP_S = 12.0        # then this much music before re-checking
MIN_CHECK_SPACING_S = 20.0
OTHER_FRESH_S = 75.0      # <prefix>/audible repeats every 30 s
PROGRESS_EVERY_S = 10.0
TV_CACHE_S = 30.0
REQUEST_TIMEOUT_S = 20.0

VAD_FRAME = 480           # Silero 30 ms frame

# Topics hang off the now-playing prefix (vinyl.topic_prefix in the bridge
# config; shairport-sync's mqtt.topic), the feed the display already reads.
DEFAULT_PREFIX = "shairport"


def topics(prefix: str = DEFAULT_PREFIX) -> dict[str, str]:
    """The feed's topics under a prefix: track, progress, cover, audible, playing."""
    p = prefix.rstrip("/")
    return {"track": f"{p}/track", "progress": f"{p}/track/progress", "cover": f"{p}/cover",
            "audible": f"{p}/audible", "playing": f"{p}/playing"}
SOURCE_LABEL = "Vinyl"


# ── pure helpers (unit-testable) ─────────────────────────────────────────────


def chunk_rms(data: bytes) -> float:
    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text.lower())
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


@dataclass
class Song:
    title: str
    artist: str
    album: str = ""
    year: str = ""
    cover_url: str = ""
    offset_s: float = 0.0       # where in the song the clip started
    duration_s: float | None = None
    clip_start: float = 0.0     # wall time the clip started

    @property
    def key(self) -> str:
        return f"{norm(self.artist)}::{norm(self.title)}"

    def position(self, now: float) -> float:
        return max(0.0, self.offset_s + (now - self.clip_start))

    def ends_at(self) -> float | None:
        if not self.duration_s:
            return None
        return self.clip_start + max(0.0, self.duration_s - self.offset_s)


def parse_shazam(out: dict, clip_start: float) -> Song | None:
    track = out.get("track") or {}
    title, artist = (track.get("title") or "").strip(), (track.get("subtitle") or "").strip()
    if not title or not artist:
        return None
    album = year = ""
    for section in track.get("sections") or []:
        for item in section.get("metadata") or []:
            if item.get("title") == "Album":
                album = album or str(item.get("text") or "")
            elif item.get("title") == "Released":
                year = year or str(item.get("text") or "")
    images = track.get("images") or {}
    matches = out.get("matches") or [{}]
    try:
        offset = float(matches[0].get("offset") or 0.0)
    except (TypeError, ValueError):
        offset = 0.0
    return Song(title=title, artist=artist, album=album, year=year,
                cover_url=images.get("coverarthq") or images.get("coverart") or "",
                offset_s=offset, clip_start=clip_start)


def pick_duration(results: list[dict], song: Song) -> float | None:
    """Deezer search hits → the duration of the one that is this song."""
    want_artist, want_title = norm(song.artist), norm(song.title)
    for hit in results:
        artist = norm((hit.get("artist") or {}).get("name", ""))
        title = norm(hit.get("title", ""))
        if not artist or not title:
            continue
        artist_ok = artist == want_artist or artist in want_artist or want_artist in artist
        title_ok = title == want_title or title.startswith(want_title) or want_title.startswith(title)
        if artist_ok and title_ok and hit.get("duration"):
            return float(hit["duration"])
    return None


class Activity:
    """Per-chunk loudness over a sliding window, with running totals (this
    runs on every audio chunk)."""

    def __init__(self, window_s: float):
        self.window_s = window_s
        self._items: deque[tuple[float, float, bool]] = deque()
        self._total = 0.0
        self._loud = 0.0

    def add(self, t: float, secs: float, loud: bool):
        self._items.append((t, secs, loud))
        self._total += secs
        self._loud += secs if loud else 0.0
        while self._items and t - self._items[0][0] > self.window_s:
            _, old, was_loud = self._items.popleft()
            self._total -= old
            self._loud -= old if was_loud else 0.0

    def clear(self):
        self._items.clear()
        self._total = self._loud = 0.0

    def covered(self) -> float:
        return self._total

    def loud_fraction(self) -> float:
        return self._loud / self._total if self._total > 1e-9 else 0.0


@dataclass
class Schedule:
    """When the next check may run, and why. Pure, for tests."""
    next_try: float = 0.0
    misses: int = 0
    last_check: float = 0.0
    gap_at: float | None = None
    quiet_since: float | None = None

    def miss(self, now: float):
        self.next_try = now + BACKOFF_S[min(self.misses, len(BACKOFF_S) - 1)]
        self.misses += 1

    def reset(self):
        self.next_try = 0.0
        self.misses = 0


# ── recogniser ───────────────────────────────────────────────────────────────


class ProxyDown(Exception):
    pass


class Recogniser:
    """Shazam through the SOCKS proxy. `identify` → raw shazamio dict or None
    (no match). Raises ProxyDown when the proxy can't be reached."""

    def __init__(self, proxy: str):
        self.proxy = proxy
        self._shazam = None

    def _connector(self):
        from aiohttp_socks import ProxyConnector
        url = self.proxy.replace("socks5h://", "socks5://")
        return ProxyConnector.from_url(url, rdns=True)

    def _client(self):
        from aiohttp_retry import ExponentialRetry, RetryClient
        from shazamio import HTTPClient

        recogniser = self

        class ProxiedClient(HTTPClient):
            # shazamio's own `proxy=` is aiohttp's, which only speaks HTTP proxies.
            def _ensure_client(self):
                loop = asyncio.get_running_loop()
                if self._retry_client is None or self._loop is not loop:
                    self._retry_client = RetryClient(
                        retry_options=self.retry_options, raise_for_status=False,
                        trace_configs=[self.trace_config], connector=recogniser._connector())
                    self._loop = loop
                return self._retry_client

        return ProxiedClient(retry_options=ExponentialRetry(attempts=2))

    async def identify(self, wav: bytes) -> dict | None:
        from aiohttp_socks import ProxyError
        from shazamio import Shazam
        if self._shazam is None:
            self._shazam = Shazam(http_client=self._client())
        try:
            out = await asyncio.wait_for(self._shazam.recognize(wav), REQUEST_TIMEOUT_S)
        except (ProxyError, ConnectionRefusedError, OSError) as exc:
            raise ProxyDown(str(exc)) from exc
        return out if out.get("track") else None

    async def get(self, url: str, params: dict | None = None) -> bytes | None:
        """A plain GET through the proxy (Deezer, cover art). None on failure."""
        import aiohttp
        try:
            async with aiohttp.ClientSession(connector=self._connector()) as s:
                async with s.get(url, params=params,
                                 timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)) as r:
                    return await r.read() if r.status == 200 else None
        except Exception as exc:  # noqa: BLE001 — extras, never fatal
            log.info("vinyl: GET %s failed: %s", url.split("?")[0], exc)
            return None


# ── the listener ─────────────────────────────────────────────────────────────


class VinylListener:
    def __init__(self, cfg: dict, mqtt_client, server_base: str, spawn, vad_factory):
        self.loud_rms = float(cfg.get("loud_rms", 250))
        self.loud_fraction = float(cfg.get("loud_fraction", 0.75))
        self.speech_skip = float(cfg.get("speech_skip", 0.85))
        self.skip_when_tv = bool(cfg.get("skip_when_tv", True))
        self.recogniser = Recogniser(cfg.get("proxy", "socks5h://127.0.0.1:1080"))
        self.prefix = str(cfg.get("topic_prefix", DEFAULT_PREFIX)).rstrip("/")
        self.topics = topics(self.prefix)
        self.subscribe_topics = (self.topics["audible"], self.topics["playing"])
        self.mqtt = mqtt_client
        self.server_base = server_base.rstrip("/")
        self._spawn = spawn
        self._vad = vad_factory()

        self._buf: deque[bytes] = deque()
        self._buf_bytes = 0
        self._activity = Activity(LISTEN_WINDOW_S)
        self._sched = Schedule()
        self._checking = False
        self._song: Song | None = None
        self._last_loud = 0.0
        self._last_progress = 0.0
        self._other_audible: tuple[bool, float] = (False, 0.0)
        self._other_playing = False
        self._tv: tuple[bool, float] = (False, 0.0)

    # MQTT (paho thread → bounced onto the loop by the bridge)
    def on_mqtt(self, topic: str, payload: bytes):
        text = payload.decode("utf-8", "replace").strip()
        if topic == self.topics["audible"]:
            self._other_audible = (text == "1", time.time())
        elif topic == self.topics["playing"]:
            self._other_playing = text in ("1", "true", "yes")

    def other_playing(self, now: float) -> bool:
        audible, at = self._other_audible
        return self._other_playing or (audible and now - at < OTHER_FRESH_S)

    # audio (event loop, every chunk)
    def feed(self, data: bytes, muted: bool):
        now = time.time()
        if muted or self.other_playing(now):
            # Antigua talking, or the Pi itself playing: neither is the record.
            self._buf.clear()
            self._buf_bytes = 0
            self._activity.clear()
            self._sched.quiet_since = None
            if self._song is not None:
                if muted:
                    self._last_loud = now  # her reply isn't the record ending
                else:
                    log.info("vinyl: other playback started — dropping %s", self._song.title)
                    self._song = None      # AirPlay/MA own the screen now; no stop
                    self._post_state()
            return

        self._buf.append(data)
        self._buf_bytes += len(data)
        while self._buf_bytes > BUFFER_S * BYTES_PER_S and len(self._buf) > 1:
            self._buf_bytes -= len(self._buf.popleft())

        loud = chunk_rms(data) >= self.loud_rms
        self._activity.add(now, len(data) / BYTES_PER_S, loud)
        self._track_quiet(now, loud)

        if self._song is not None:
            self._while_playing(now)
        elif (not self._checking and now >= self._sched.next_try
              and self._activity.covered() >= LISTEN_WINDOW_S * 0.95
              and self._activity.loud_fraction() >= self.loud_fraction):
            self._start_check("music-like room")

    def _track_quiet(self, now: float, loud: bool):
        s = self._sched
        if loud:
            if s.quiet_since is not None:
                quiet = now - s.quiet_since
                if GAP_MIN_S <= quiet <= GAP_MAX_S and self._song is not None:
                    s.gap_at = now
                if quiet >= QUIET_RESET_S and self._song is None and s.misses:
                    s.reset()  # a fresh listening session
            s.quiet_since = None
            self._last_loud = now
        elif s.quiet_since is None:
            s.quiet_since = now

    def _while_playing(self, now: float):
        song, s = self._song, self._sched
        if now - self._last_loud >= SILENCE_STOP_S:
            log.info("vinyl: %ds quiet — record over", SILENCE_STOP_S)
            self._stop()
            return
        if now - self._last_progress >= PROGRESS_EVERY_S:
            self._last_progress = now
            self._publish(self.topics["progress"], self._progress(now))
        if self._checking or now - s.last_check < MIN_CHECK_SPACING_S or now < s.next_try:
            return
        ends = song.ends_at()
        if ends is not None and now >= ends + END_GRACE_S and s.last_check < ends:
            self._start_check("song should have ended")
        elif s.gap_at is not None and now - s.gap_at >= AFTER_GAP_S:
            s.gap_at = None
            self._start_check("gap between tracks")
        elif now - s.last_check >= SAFETY_RECHECK_S:
            self._start_check("safety re-check")

    # the check (one at a time, off the audio path)
    def _start_check(self, reason: str):
        if self._buf_bytes < CLIP_S * BYTES_PER_S * 0.9:
            return
        pcm = b"".join(self._buf)[-int(CLIP_S * BYTES_PER_S):]
        clip_start = time.time() - len(pcm) / BYTES_PER_S
        self._checking = True
        self._sched.last_check = time.time()
        self._spawn(self._check(pcm, clip_start, reason))

    async def _check(self, pcm: bytes, clip_start: float, reason: str):
        try:
            await self._check_inner(pcm, clip_start, reason)
        except Exception:
            log.exception("vinyl: check failed")
            self._missed(time.time())
        finally:
            self._checking = False

    async def _check_inner(self, pcm: bytes, clip_start: float, reason: str):
        now = time.time()
        speech = await asyncio.to_thread(self._speech_prob, pcm)
        if speech >= self.speech_skip:
            log.info("vinyl: %s — mostly speech (%.2f), not checking", reason, speech)
            self._missed(now)
            return
        if self.skip_when_tv and await self._tv_playing():
            log.info("vinyl: %s — the TV is playing, not checking", reason)
            self._missed(now)
            return
        log.info("vinyl: checking (%s, speech %.2f)", reason, speech)
        try:
            out = await self.recogniser.identify(to_wav(pcm))
        except ProxyDown as exc:
            log.warning("vinyl: proxy unreachable (%s) — skipped, home IP not used", exc)
            self._missed(now)
            return
        song = parse_shazam(out, clip_start) if out else None
        if song is None:
            log.info("vinyl: no match")
            self._missed(now)
            return
        self._sched.reset()
        if self._song is not None and song.key == self._song.key:
            song.duration_s = self._song.duration_s
            song.cover_url = song.cover_url or self._song.cover_url
            self._song = song   # same song: just re-anchor the position
            log.info("vinyl: still %s — %s (at %.0fs)", song.artist, song.title, song.offset_s)
            return
        if self.other_playing(time.time()):
            return  # something else started while Shazam was thinking
        song.duration_s = await self._duration(song)
        self._song = song
        self._sched.gap_at = None
        self._last_loud = time.time()
        log.info("vinyl: MATCH %s — %s (%s, at %.0fs of %s)", song.artist, song.title,
                 song.album or "?", song.offset_s,
                 f"{song.duration_s:.0f}s" if song.duration_s else "?")
        self._announce(song)
        if song.cover_url:
            cover = await self.recogniser.get(song.cover_url)
            if cover and self._song is song:
                self.mqtt.publish(self.topics["cover"], cover)

    def _missed(self, now: float):
        if self._song is None:
            self._sched.miss(now)
            return
        ends = self._song.ends_at()
        if ends is not None and now >= ends:
            # Past the old song's end and Shazam doesn't know this one: showing
            # the old title would be wrong.
            log.info("vinyl: unknown track after %s — clearing", self._song.title)
            self._stop()
            self._sched.miss(now)
        else:
            self._sched.next_try = now + MISS_RECHECK_S

    def _speech_prob(self, pcm: bytes) -> float:
        samples = np.frombuffer(pcm, dtype=np.int16)
        self._vad.reset_states()
        probs = [float(self._vad.predict(samples[i:i + VAD_FRAME], frame_size=VAD_FRAME))
                 for i in range(0, len(samples) - VAD_FRAME + 1, VAD_FRAME)]
        return float(np.mean(probs)) if probs else 0.0

    async def _tv_playing(self) -> bool:
        playing, at = self._tv
        if time.time() - at < TV_CACHE_S:
            return playing
        import aiohttp
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(f"{self.server_base}/vinyl/tv",
                                 timeout=aiohttp.ClientTimeout(total=8)) as r:
                    playing = bool((await r.json()).get("playing")) if r.status == 200 else False
        except Exception as exc:  # noqa: BLE001 — server down: don't block the record
            log.info("vinyl: TV check failed (%s) — assuming not playing", exc)
            playing = False
        self._tv = (playing, time.time())
        return playing

    async def _duration(self, song: Song) -> float | None:
        raw = await self.recogniser.get("https://api.deezer.com/search",
                                        {"q": f"{song.artist} {song.title}", "limit": "10"})
        try:
            return pick_duration(json.loads(raw or b"{}").get("data") or [], song)
        except (ValueError, AttributeError):
            return None

    # publishing
    def _progress(self, now: float) -> dict:
        out = {"position_s": round(self._song.position(now), 1), "playing": True}
        if self._song.duration_s:
            out["duration_s"] = self._song.duration_s
        return out

    def _announce(self, song: Song):
        now = time.time()
        self._last_progress = now
        payload = {"replace": True, "title": song.title, "artist": song.artist,
                   "source": SOURCE_LABEL, **self._progress(now)}
        if song.album:
            payload["album"] = song.album
        if song.year:
            payload["year"] = song.year
        self._publish(self.topics["track"], payload)
        self._post_state()

    def _stop(self):
        self._song = None
        self._publish(self.topics["track"], {"replace": True, "playing": False})
        self._post_state()

    def _publish(self, topic: str, payload: dict):
        self.mqtt.publish(topic, json.dumps(payload))

    def _post_state(self):
        song = self._song
        body = ({"title": song.title, "artist": song.artist, "album": song.album,
                 "at": time.time()} if song else {})
        self._spawn(self._send_state(body))

    async def _send_state(self, body: dict):
        import aiohttp
        try:
            async with aiohttp.ClientSession() as s:
                await s.post(f"{self.server_base}/vinyl", json=body,
                             timeout=aiohttp.ClientTimeout(total=5))
        except Exception as exc:  # noqa: BLE001 — only "what song is this" needs it
            log.debug("vinyl: state post failed: %s", exc)
