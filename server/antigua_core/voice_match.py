"""Match a new cloned voice's pitch to the person's own recordings (2026-12-07).

A fresh ZONOS clone usually comes out at the wrong pitch: the 2026-12-06 clone of
the second household voice ran ~250 Hz against her ~211 Hz reading voice and
~178 Hz chatting voice, and fixing it took a listening session. This does the
same steps without a person in the loop:

1. Measure the recordings: the median pitch and spread (5th-95th percentile, in
   semitones) of the scripted takes (EN1-8) and of the free talk (EN_FREE).
2. Aim mostly at the chatting voice: 60% free talk, 40% reading (user decision
   2026-12-07; this reproduces the 12-06 English pick, ~188 Hz).
3. Render test lines over a few pitch.pitch steps, then pitch.pitch_range 0-2 at
   the best step, measuring each render's pitch, spread and likeness (cosine of
   its ZONOS speaker embedding to the pack's).
4. Keep the candidate nearest the target among those within LIKENESS_SLACK of the
   best likeness seen: never trade away much of what makes it sound like them.

Also measures the recordings' vowel tilt (tilt_db), done by hand on 12-06.
Pure measuring and choosing live here; the ZONOS calls are passed in (tests).
"""

from __future__ import annotations

import base64
import json
import logging
import subprocess
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger("antigua_core")

ZONOS = "http://127.0.0.1:5510"
CHAT_WEIGHT = 0.6            # target = 60% chatting voice, 40% reading voice (user decision 2026-12-07)
# Any pitch shift costs some likeness (the print carries the clone's own pitch).
# 12-06 the user kept pitch -1.5 at ~0.60 against the unshifted ~0.69, and turned
# down -2 at ~0.55: a 0.10 loss is the most they took.
LIKENESS_SLACK = 0.10
SPREAD_WEIGHT = 0.3          # a semitone of spread error counts this much against one of median pitch
PITCH_STEPS = (0.5, 1.0, 1.5, 2.0, 2.5, 3.0)   # pitch.pitch doses tried, in the direction needed
RANGES = (0, 1, 2)
LINES = {
    "en": ["It's sixty-eight degrees and clear right now, with a high of seventy-four.",
           "Well, honestly, I think the second one sounds better, but I could be talked out of it.",
           "Okay, your pasta timer is done, and the oven's still on, just so you know."],
    "es": ["Ahorita hace veinte grados y está despejado, con una máxima de veinticuatro.",
           "Pues, la verdad, creo que el segundo suena mejor, pero me pueden convencer.",
           "Oye, ya terminó tu temporizador de la pasta, y el horno sigue prendido."],
}
SEEDS = (7, 11)


# ── measuring ───────────────────────────────────────────────────────────────

def _frames16k(x: np.ndarray, sr: int) -> np.ndarray | None:
    if x.ndim > 1:
        x = x.mean(axis=1)
    y = np.interp(np.arange(0, len(x) / sr, 1 / 16000), np.arange(len(x)) / sr, x)
    n = (len(y) - 640) // 160
    if n < 5:
        return None
    fr = y[np.arange(640)[None, :] + 160 * np.arange(n)[:, None]]
    return fr - fr.mean(axis=1, keepdims=True), y


def f0_track(x: np.ndarray, sr: int) -> np.ndarray:
    """Pitch (Hz) of the loud, clearly voiced 40 ms frames: autocorrelation over
    70-400 Hz. The same measure the 12-06 session used."""
    got = _frames16k(x, sr)
    if got is None:
        return np.empty(0)
    fr, y = got
    loud = np.sqrt((fr ** 2).mean(axis=1)) >= 0.3 * np.sqrt((y ** 2).mean())
    ac = np.fft.irfft(np.abs(np.fft.rfft(fr, 1280)) ** 2)[:, :640]
    seg = ac[:, 40:229]
    lag = seg.argmax(axis=1) + 40
    ok = loud & (seg.max(axis=1) > 0.5 * ac[:, 0])
    return 16000 / lag[ok]


def vowel_tilt_db(x: np.ndarray, sr: int) -> float | None:
    """dB of 1.5-4 kHz over 100-1000 Hz on voiced frames. Same measure as the TTS
    server's _vowel_tilt_db, which shelves each take toward a pack's tilt_db."""
    got = _frames16k(x, sr)
    if got is None:
        return None
    fr, y = got
    loud = np.sqrt((fr ** 2).mean(axis=1)) >= 0.3 * np.sqrt((y ** 2).mean())
    ac = np.fft.irfft(np.abs(np.fft.rfft(fr, 1280)) ** 2)[:, :640]
    voiced = loud & (ac[:, 53:229].max(axis=1) > 0.45 * ac[:, 0])
    if voiced.sum() < 5:
        return None
    p = np.abs(np.fft.rfft(fr[voiced] * np.hanning(640))) ** 2
    f = np.fft.rfftfreq(640, 1 / 16000)
    hi, lo = p[:, (f > 1500) & (f < 4000)].sum(), p[:, (f > 100) & (f < 1000)].sum()
    return float(10 * np.log10(hi / lo)) if hi > 0 and lo > 0 else None


@dataclass
class PitchStats:
    hz: float          # median pitch
    spread: float      # 5th-95th percentile, semitones

    def __str__(self):
        return f"{self.hz:.0f} Hz / {self.spread:.1f} st"


def stats(tracks: list[np.ndarray]) -> PitchStats | None:
    f = np.concatenate([t for t in tracks if len(t)]) if any(len(t) for t in tracks) else np.empty(0)
    if len(f) < 50:
        return None
    st = 12 * np.log2(f / np.median(f))
    p5, p95 = np.percentile(st, [5, 95])
    return PitchStats(float(np.median(f)), float(p95 - p5))


def read_audio(path: Path) -> tuple[np.ndarray, int]:
    """Any recording as mono float32 at 24 kHz (ffmpeg reads m4a, mp3, wav...)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "24000",
                          "-f", "f32le", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32), 24000


def target(read: PitchStats | None, free: PitchStats | None) -> PitchStats:
    """Where the clone should land: mostly the chatting voice (CHAT_WEIGHT), and
    its spread. With only one kind of recording, that one."""
    if read and free:
        hz = 2 ** (CHAT_WEIGHT * np.log2(free.hz) + (1 - CHAT_WEIGHT) * np.log2(read.hz))
        return PitchStats(float(hz), CHAT_WEIGHT * free.spread + (1 - CHAT_WEIGHT) * read.spread)
    if read or free:
        return read or free
    raise ValueError("no pitch in the recordings")


# ── choosing ────────────────────────────────────────────────────────────────

@dataclass
class Candidate:
    pitch: float
    range: int
    got: PitchStats
    likeness: float

    @property
    def controls(self) -> dict:
        c = {}
        if self.pitch:
            c["pitch.pitch"] = self.pitch
        if self.range:
            c["pitch.pitch_range"] = self.range
        return c

    def error(self, aim: PitchStats) -> float:
        return abs(12 * np.log2(self.got.hz / aim.hz)) + SPREAD_WEIGHT * abs(self.got.spread - aim.spread)

    def __str__(self):
        return f"pitch {self.pitch:+.1f} range {self.range}: {self.got}, likeness {self.likeness:.2f}"


def choose(cands: list[Candidate], aim: PitchStats) -> Candidate:
    """Nearest the target among the candidates that still sound like them."""
    best_like = max(c.likeness for c in cands)
    ok = [c for c in cands if c.likeness >= best_like - LIKENESS_SLACK]
    return min(ok, key=lambda c: (c.error(aim), -c.likeness))


@dataclass
class Match:
    lang: str
    read: PitchStats | None
    free: PitchStats | None
    aim: PitchStats
    pick: Candidate
    tried: list[Candidate] = field(default_factory=list)
    tilt_db: float | None = None

    def comment(self) -> str:
        theirs = ", ".join(f"{k} {v}" for k, v in (("read", self.read), ("chat", self.free)) if v)
        return (f"{self.lang}: auto pitch match: theirs {theirs}; aim {self.aim}; "
                f"picked {self.pick} of {len(self.tried)} tried")


def match(lang: str, recordings: dict[str, list[Path]], base_controls: dict,
          render: Callable[[str, dict, int], tuple[np.ndarray, int]],
          likeness: Callable[[np.ndarray, int], float]) -> Match:
    """recordings: {"read": [...], "free": [...]} of one language. render(text,
    controls, seed) -> audio; likeness(audio) -> cosine to the pack. Returns the
    pitch controls to lay over base_controls (whose pitch.* are ignored)."""
    tracks: dict[str, list[np.ndarray]] = {"read": [], "free": []}
    tilts = []
    for kind, paths in recordings.items():
        for p in paths:
            x, sr = read_audio(p)
            tracks[kind].append(f0_track(x, sr))
            t = vowel_tilt_db(x, sr)
            if t is not None:
                tilts.append(t)
    read, free = stats(tracks["read"]), stats(tracks["free"])
    aim = target(read, free)
    base = {k: v for k, v in base_controls.items() if not k.startswith("pitch.")}
    tried: list[Candidate] = []

    def trial(pitch: float, rng: int) -> Candidate:
        ctl = dict(base)
        if pitch:
            ctl["pitch.pitch"] = pitch
        if rng:
            ctl["pitch.pitch_range"] = rng
        f0s, likes = [], []
        for line, seed in ((ln, sd) for ln in LINES[lang] for sd in SEEDS):
            x, sr = render(line, ctl, seed)
            f0s.append(f0_track(x, sr))
            likes.append(likeness(x, sr))
        got = stats(f0s) or PitchStats(float("nan"), float("nan"))
        c = Candidate(pitch, rng, got, float(np.mean(likes)))
        log.info("Voice match %s: %s", lang, c)
        tried.append(c)
        return c

    first = trial(0.0, 0)
    if not np.isfinite(first.got.hz):
        raise RuntimeError("no pitch in the renders")
    # Walk pitch.pitch toward the target until it passes it (or likeness falls off).
    sign = -1.0 if first.got.hz > aim.hz else 1.0
    prev = first
    for step in PITCH_STEPS:
        c = trial(sign * step, 0)
        passed = (c.got.hz - aim.hz) * (prev.got.hz - aim.hz) <= 0
        if passed:
            trial((prev.pitch + c.pitch) / 2, 0)    # the response is uneven: one look between
            break
        if c.likeness < max(x.likeness for x in tried) - 2 * LIKENESS_SLACK:
            break
        prev = c
    at = choose(tried, aim)
    for rng in RANGES[1:]:
        trial(at.pitch, rng)
    pick = choose(tried, aim)
    return Match(lang, read, free, aim, pick, tried, float(np.median(tilts)) if tilts else None)


# ── ZONOS, for the real thing ───────────────────────────────────────────────

def zpost(path: str, body: dict | None, session: str, method: str = "POST", timeout: float = 120):
    req = urllib.request.Request(ZONOS + path, json.dumps(body).encode() if body is not None else None,
                                 {"Content-Type": "application/json", "X-TTS-Session-ID": session}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def wav24k(path_or_audio) -> bytes:
    """A recording (path) or float audio at 24 kHz as 24 kHz mono 16-bit wav bytes."""
    if isinstance(path_or_audio, (str, Path)):
        return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path_or_audio), "-ac", "1", "-ar", "24000",
                               "-f", "wav", "-"], check=True, capture_output=True).stdout
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", "24000", "-ac", "1", "-i", "-",
                           "-f", "wav", "-"], input=np.asarray(path_or_audio, np.float32).tobytes(),
                          check=True, capture_output=True).stdout


def speaker_vec(wav: bytes, label: str, session: str) -> np.ndarray:
    body = {"label": label, "speaker_audio_base64": base64.b64encode(wav).decode(),
            "speaker_audio_name": label + ".wav"}
    sid = json.loads(zpost("/v2/speakers", body, session))["id"]
    return np.array(json.loads(zpost(f"/v2/speakers/{sid}/embedding", None, session, "GET"))["embedding"],
                    dtype=np.float32)


def zonos_wav(emb_path: Path, conditions: dict | None, session: str):
    """text, controls, seed -> ZONOS's own wav bytes (44.1 kHz), in this voice."""
    emb = base64.b64encode(Path(emb_path).read_bytes()).decode()

    def wav(text: str, controls: dict, seed: int) -> bytes:
        body = {"text": text, "speaker_embedding_base64": emb, "speaker_mode": "embedding",
                "controls": controls, "seed": seed, "format": "wav", "stream": False}
        if conditions:
            body["condition_values"] = conditions
        return zpost("/v2/generate", body, session)
    return wav


def zonos_render(emb_path: Path, conditions: dict | None, session: str):
    """Like zonos_wav, as audio for measuring: (float32 at 24 kHz, 24000)."""
    wav = zonos_wav(emb_path, conditions, session)
    return lambda text, controls, seed: read_audio_bytes(wav(text, controls, seed))


def read_audio_bytes(wav: bytes) -> tuple[np.ndarray, int]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-ac", "1", "-ar", "24000", "-f", "f32le", "-"],
                         input=wav, check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32), 24000


def zonos_likeness(emb_path: Path, session: str):
    ref = np.load(emb_path).astype(np.float32)

    def likeness(x: np.ndarray, sr: int) -> float:
        v = speaker_vec(wav24k(x), "match-" + uuid.uuid4().hex[:6], session)
        return float(v @ ref / np.linalg.norm(v) / np.linalg.norm(ref))
    return likeness
