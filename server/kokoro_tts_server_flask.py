#!/usr/bin/env python3
"""Lightweight Kokoro TTS server using kokoro-onnx (ONNX runtime, no PyTorch).

Serves POST /tts with {"text": "...", "speed": 0.9, "lang": "en", "say": {...}}
-> WAV bytes. lang is "en" (default) or "es". say maps names (one word or a
phrase) to misaki phonemes the caller has learned. The X-Names header lists,
URL-quoted and |-joined, the proper names misaki had to guess, so the caller
can look them up (antigua_core/pronounce.py).

Pronunciation order for English: the fixed and local MISAKI_SAY entries, then
Spanish names in Spanish (names_es.py, via espeak es-419), then the request's
say, then misaki.
Runs on port 5500 on both the primary (main TTS, localhost only) and the
backup box (backup for the primary, and TTS for the fallback server).

Voice is a fixed blend ("Antigua"): mostly af_bella + af_heart for a warm,
even delivery, with ef_dora mixed in to give the English a Latin-American
Spanish inflection. Spanish replies flip the proportions (mostly ef_dora, some
bella/heart) so she still sounds like herself, with Spanish phonemes. Blend
weights and the default speed live in BLENDS / SPEED below — the primary
server can override speed per request.

English goes through misaki (Kokoro's own G2P, dictionary + POS-aware) when
it's installed, else espeak; Spanish always uses espeak es-419. Replies are
spoken sentence by sentence with a short gap, then given a gentle high-shelf
cut and a fixed loudness (see _polish).

ZONOS3 front voice (optional, primary only): when ZONOS_URL and ZONOS_VOICE are
set (the unit's 50-zonos.conf drop-in), each request goes to the local
zonos3-server first (ZONOS3-Mini on the GPU, the voice in ZONOS_VOICE plus the
ZONOS_CONTROLS below) and Kokoro only speaks when that fails. The backup box
has no such drop-in, so it stays pure Kokoro. Roll back by removing the
drop-in (server/scripts/tts_engine.sh kokoro).
"""
import base64
import copy
import difflib
import hashlib
import io
import json
import os
import re
import threading
import time
import unicodedata
import urllib.request
from pathlib import Path

import numpy as np
import onnxruntime as rt
import soundfile as sf
from flask import Flask, request, Response
from urllib.parse import quote

import names_es

from kokoro_onnx import Kokoro
from phonemizer.backend import EspeakBackend
from phonemizer.phonemize import _phonemize
from phonemizer.separator import default_separator

app = Flask(__name__)

MODELS_DIR = Path(__file__).parent / "models"   # overridden by --models-dir

# "Antigua" voice: bella/heart warmth with a ~25% ef_dora accent pull; for
# Spanish, ef_dora leads (an English voice reading Spanish sounds foreign).
BLENDS = {
    "en": {"ef_dora": 0.25, "af_bella": 0.45, "af_heart": 0.30},   # kept after 10-18 A/B
    "es": {"ef_dora": 0.70, "af_bella": 0.20, "af_heart": 0.10},
}
# es-419 = Latin American Spanish: seseo ("cinco" → sinko) and yeísmo. Plain
# "es" is Castilian ("θinko"), a mismatch for ef_dora, a Latin American voice.
ESPEAK_LANG = {"en": "en-us", "es": "es-419"}
SPEED = 0.90            # default delivery rate; requests may override
SPEED_MIN, SPEED_MAX = 0.7, 1.15
SAMPLE_RATE = 24000
SENTENCE_GAP_S = 0.16   # breath between sentences (kokoro-onnx joins chunks flush)
SHELF_HZ, SHELF_DB = 6000, -3.0   # soften Kokoro's slightly sharp top end
TARGET_RMS_DB = -20.0   # every reply at the same loudness
ROOM_WET = 0.0          # 0 = dry; ~0.08 adds a faint small-room tail

# Respellings clean_for_tts makes for espeak, given exact phonemes under
# misaki (which stresses "Antigwa" as ant-ih-GWAH). misaki's US set: O = oʊ.
# Her name is said the Spanish way, like the city (espeak es-419's phonemes).
MISAKI_SAY = {"Antigwa": "antˈiɣwa", "antigwa": "antˈiɣwa", "No-ee": "nˈOˌi"}
# Local additions ({"word": "misaki phonemes"}) kept out of git, e.g. names.
SAY_FILE = os.environ.get("KOKORO_SAY_FILE", "/etc/antigua/tts_say.json")
if os.path.exists(SAY_FILE):
    with open(SAY_FILE) as f:
        MISAKI_SAY.update(json.load(f))
_MISAKI_SAY_RE = re.compile("|".join(rf"(?<![\w-]){re.escape(w)}(?![\w-])" for w in MISAKI_SAY))
_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+(?=\S)")

kokoro = None
_voices = {}           # lang -> precomputed blended style vector
_espeak_lock = threading.Lock()   # espeak (ours and misaki's fallback) isn't thread-safe
_misaki = None          # misaki G2P for English, or None → espeak
USE_MISAKI = True       # --g2p espeak turns it off


def _reuse_espeak(tokenizer):
    """Phonemize with one long-lived espeak backend.

    kokoro-onnx calls phonemizer.phonemize() per request, which builds a fresh
    espeak backend each time — and each one copies libespeak-ng.so into its own
    /tmp dir that is never freed while the process lives (~1.3 MB of disk plus
    mapped memory per request). On 2026-09-24 that filled /tmp overnight and
    every request 500'd. Output is identical; espeak isn't thread-safe, hence
    the lock.
    """
    backends = {code: EspeakBackend(code, preserve_punctuation=True, with_stress=True)
                for code in ESPEAK_LANG.values()}
    lock = _espeak_lock

    def phonemize(text, lang="en-us", norm=True):
        if lang not in backends:
            raise ValueError(f"unsupported language {lang!r}")
        if norm and lang == "en-us":   # kokoro's normalizer is English-only
            text = tokenizer.normalize_text(text)
        with lock:
            phonemes = _phonemize(backends[lang], text, default_separator, False, 1, False, False)
        return "".join(p for p in phonemes if p in tokenizer.vocab).strip()

    tokenizer.phonemize = phonemize


def _load_misaki():
    """misaki needs spaCy (venv-tts on Python 3.13); without it, stay on espeak."""
    try:
        from misaki import en, espeak
        return en.G2P(trf=False, british=False, fallback=espeak.EspeakFallback(british=False))
    except Exception as exc:   # ImportError, or spaCy's model missing
        print(f"misaki unavailable ({exc!r}); English uses espeak")
        return None


_es_cache = {}


def _spanish_phonemes(word):
    """A Spanish name in es-419 phonemes, for an English sentence."""
    if word not in _es_cache:
        if len(_es_cache) > 5000:
            _es_cache.clear()
        _es_cache[word] = kokoro.tokenizer.phonemize(word, "es-419")
    return _es_cache[word]


def _say_regex(say):
    keys = sorted((k for k in say if k.strip()), key=len, reverse=True)
    if not keys:
        return None
    return re.compile("|".join(rf"(?<![\w-]){re.escape(k)}(?![\w-])" for k in keys))


def _overrides(text, say=None):
    """[(start, end, phonemes)] for the words we pronounce ourselves, by priority."""
    spans = [(m.start(), m.end(), MISAKI_SAY[m.group(0)]) for m in _MISAKI_SAY_RE.finditer(text)]

    def free(a, b):
        return all(b <= s or a >= e for s, e, _ in spans)

    say = say or {}
    phrases = {k: v for k, v in say.items() if " " in k.strip()}
    words = {k: v for k, v in say.items() if k not in phrases}

    def learned(table):
        rx = _say_regex(table)
        for m in rx.finditer(text) if rx else ():
            if free(m.start(), m.end()) and table[m.group(0)]:
                spans.append((m.start(), m.end(), table[m.group(0)]))

    learned(phrases)   # a whole learned name ("Lupita Nyong'o") beats its parts
    if kokoro is not None:
        for a, b, spelling in names_es.find(text):
            if free(a, b):
                spans.append((a, b, _spanish_phonemes(spelling)))
    learned(words)
    return sorted(spans)


def _guessed_names(tokens, own):
    """Runs of proper nouns ("Peso Pluma", "Hayao Miyazaki") with at least one
    word misaki had no dictionary entry for, so it guessed."""
    lex = _misaki.lexicon
    runs, run, guessed = [], "", False
    for t in tokens + [None]:
        if t is not None and t.tag in ("NNP", "NNPS") and t.text[:1].isupper():
            w = t.text
            run += w + t.whitespace
            guessed |= not (w in lex.golds or w in lex.silvers or w.lower() in lex.golds or w in own)
            continue
        if guessed and run.strip() not in own:
            runs.append(run.strip())
        run, guessed = "", False
    return runs


def _misaki_phonemes(text, say=None, names=None):
    spans = _overrides(text, say)
    own = {text[a:b] for a, b, _ in spans}
    out, k = [], 0
    for a, b, ph in spans:
        out += [text[k:a], f"[{text[a:b]}](/{ph}/)"]
        k = b
    out.append(text[k:])
    with _espeak_lock:
        phonemes, tokens = _misaki("".join(out))
    if names is not None:
        names += [n for n in _guessed_names(tokens, own) if n not in names]
    return phonemes


def _speak(model, text, voice, speed, lang, say=None, names=None):
    """One sentence at a time, joined by SENTENCE_GAP_S of silence."""
    gap = np.zeros(int(SAMPLE_RATE * SENTENCE_GAP_S), dtype=np.float32)
    parts = []
    for sentence in _SENTENCE_RE.split(text):
        if lang == "en" and _misaki:
            samples, _ = model.create(_misaki_phonemes(sentence, say, names), voice=voice,
                                      speed=speed, is_phonemes=True)
        else:
            samples, _ = model.create(sentence, voice=voice, speed=speed,
                                      lang=ESPEAK_LANG[lang])
        if len(samples):
            parts += [samples, gap]
    return np.concatenate(parts[:-1]) if parts else np.zeros(0, dtype=np.float32)


def _polish(x):
    """High-shelf cut, optional room tail, then a fixed RMS loudness.
    FFT-domain so it needs only numpy; replies are a few seconds long."""
    if not len(x):
        return x
    n = 1 << int(np.ceil(np.log2(len(x) + SAMPLE_RATE // 4)))   # room for the tail
    spec = np.fft.rfft(x, n)
    f = np.fft.rfftfreq(n, 1 / SAMPLE_RATE)
    shelf = 10 ** (SHELF_DB / 20)
    spec *= 1 + (shelf - 1) / (1 + (SHELF_HZ / np.maximum(f, 1)) ** 2)   # smooth shelf
    if ROOM_WET:
        rng = np.random.default_rng(7)
        t = np.arange(SAMPLE_RATE // 4)
        ir = rng.standard_normal(len(t)) * np.exp(-t / (SAMPLE_RATE * 0.05))
        spec *= (1 - ROOM_WET) + ROOM_WET * 8 * np.fft.rfft(ir / np.abs(ir).sum(), n)
    y = np.fft.irfft(spec, n)[:len(x)]
    y *= 10 ** (TARGET_RMS_DB / 20) / max(float(np.sqrt(np.mean(y ** 2))), 1e-6)
    return np.clip(y, -0.98, 0.98).astype(np.float32)


_styles = {}   # (voice id, lang) -> a voice's own Kokoro blend


def _kokoro_style(v, lang: str):
    """The Kokoro style vector for this voice: its own blend, else the house BLENDS."""
    blend = v.blends.get(lang)
    if not blend:
        return _voices[lang]
    if (v.id, lang) not in _styles:
        try:
            _styles[(v.id, lang)] = sum(kokoro.get_voice_style(n) * w for n, w in blend.items())
        except Exception as exc:   # a misspelled Kokoro voice name: the house blend, said once
            print(f"Kokoro blend for {v.id}/{lang} unusable ({exc}); house blend")
            _styles[(v.id, lang)] = _voices[lang]
    return _styles[(v.id, lang)]


def get_model():
    global kokoro
    if kokoro is None:
        model_path = MODELS_DIR / "kokoro-v1.0.onnx"
        print(f"Loading Kokoro from {model_path}...")
        t0 = time.time()
        # ONNX Runtime's default thread count spills onto E-cores (hybrid Intel CPUs) or
        # oversubscribes small CPUs; KOKORO_THREADS is set per host in a
        # systemd drop-in (docs/deployment.md). 0/unset = runtime default.
        opts = rt.SessionOptions()
        opts.intra_op_num_threads = int(os.environ.get("KOKORO_THREADS") or 0)
        sess = rt.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
        kokoro = Kokoro.from_session(sess, str(MODELS_DIR / "voices-v1.0.bin"))
        _reuse_espeak(kokoro.tokenizer)
        global _misaki
        _misaki = _load_misaki() if USE_MISAKI else None
        for lang, blend in BLENDS.items():
            _voices[lang] = sum(kokoro.get_voice_style(name) * w for name, w in blend.items())
        print(f"Kokoro ready in {time.time()-t0:.1f}s; g2p {'misaki' if _misaki else 'espeak'}; "
              f"threads {opts.intra_op_num_threads or 'default'}; "
              f"voice blends {BLENDS} speed {SPEED}")
    return kokoro


ZONOS_URL = os.environ.get("ZONOS_URL", "")          # e.g. http://127.0.0.1:5510/v2/generate
ZONOS_VOICE = os.environ.get("ZONOS_VOICE", "")      # a float32 [192] speaker-embedding .npy
ZONOS_VOICE_EN = os.environ.get("ZONOS_VOICE_EN", "")  # optional English voice (else ZONOS_VOICE)
ZONOS_SEED = int(os.environ.get("ZONOS_SEED", "1"))
# Seconds to wait for a take before Kokoro speaks. The primary's GPU is done in
# under 1 s; the backup runs ZONOS on its CPU (~0.65x real time), so it sets more,
# under the fallback server's own 20 s TTS timeout.
ZONOS_TIMEOUT_S = float(os.environ.get("ZONOS_TIMEOUT_S", "6"))
# Voice-direction doses per language (raw doses of zonos3-server's steer.gguf).
# Both languages expressive with a touch more pitch range; Spanish adds the
# Spanish-L1 accent direction, so an English voice reading Spanish doesn't
# sound like an English speaker reading Spanish. Picked by ear from samples.
ZONOS_CONTROLS = {
    "en": {"expressive.expressive": 3, "pitch.pitch_range": 1},
    "es": {"expressive.expressive": 3, "pitch.pitch_range": 1, "accents_l1.spa": 1},
}
# Every take aims at the same loudness and bandwidth (zonos3-server condition
# rows: LUFS, Hz). Unset, each take guessed its own, and a reply's two takes
# could sound like two recordings, one muffled.
ZONOS_CONDITIONS = {"en": {"fmax": 20000, "loudness": -19}, "es": {"fmax": 20000, "loudness": -19}}
# Takes still vary in clarity: each is shelved above ~1.5 kHz (at most +-5 dB) so
# its vowels' 1.5-4 kHz vs 100-1000 Hz balance lands here (measured on the picked
# sample, 2026-12-05). None = leave the take as is.
ZONOS_TILT_DB = {"en": -14.0, "es": -14.0}
ZONOS_TILT_MAX_DB = 5.0


def _apply_pack(pack) -> None:
    """Take the voice's sound from its pack (antigua_core/voices.py). The env and
    the constants above stay the fallback for anything a pack doesn't set, and
    for a box without packs (the backup)."""
    global ZONOS_VOICE, ZONOS_VOICE_EN
    for lang, s in pack.sound.items():
        if lang == "en":
            ZONOS_VOICE_EN = s.embedding
        else:
            ZONOS_VOICE = s.embedding
        if s.controls:
            ZONOS_CONTROLS[lang] = s.controls
        if s.conditions is not None:
            ZONOS_CONDITIONS[lang] = s.conditions
        if s.tilt_db is not None:
            ZONOS_TILT_DB[lang] = s.tilt_db
    if pack.sound and not ZONOS_VOICE:   # a pack with English only: it speaks Spanish too
        ZONOS_VOICE = ZONOS_VOICE_EN


_packs = {}            # voice id -> antigua_core.voices.VoicePack
_default_pack = None
try:
    from antigua_core import voices
    _packs, _default_pack = voices.packs(), voices.default()
    if ZONOS_URL:
        _apply_pack(_default_pack)
except Exception as exc:   # a missing PyYAML, a bad pack: keep the env voice, never fail to start
    print(f"Voice pack not applied ({type(exc).__name__}: {exc}); using the env voice")
# ZONOS3 babbles on after very short texts ("Done." -> "Done. I- I think he-",
# checked by speech recognition 2026-12-04; 4-word lines still repeated a phrase
# 2 times in 8, 5+ words were clean 14/14), so replies under 5 words go through
# _zonos_short (checked takes; Kokoro if no take matches).
ZONOS_MIN_WORDS = 5
ZONOS_RMS_DBFS = -20.0   # same loudness as _polish, so the two engines match


class _Voice:
    """One voice's sound, per language: what _zonos sends, what _zonos_short's
    cache is keyed on, and its Kokoro blend. A request names one by its pack id
    ("voice"); without one, or with an unknown one, the house voice speaks."""

    def __init__(self, vid: str, voice: dict, controls: dict, conditions: dict, tilt: dict, blends: dict):
        self.id = vid
        self.voice = voice            # lang -> embedding path (the short-reply cache key)
        self.controls = controls      # lang -> zonos steering doses
        self.conditions = conditions  # lang -> condition_values (absent: not sent)
        self.tilt = tilt              # lang -> target vowel tilt dB, or None
        self.blends = blends          # lang -> Kokoro blend (absent: BLENDS)
        self.tones = {}               # reply kind (chat/task/alert) -> control overrides (pack tone:)
        self.emb = {}                 # lang -> base64 embedding; empty: Kokoro only

    def load(self) -> "_Voice":
        try:
            self.emb["es"] = base64.b64encode(Path(self.voice["es"]).read_bytes()).decode()
        except OSError as exc:
            print(f"ZONOS voice {self.id} unreadable ({exc}); Kokoro only")
            return self
        self.emb["en"] = self.emb["es"]
        if self.voice["en"] != self.voice["es"]:
            try:
                self.emb["en"] = base64.b64encode(Path(self.voice["en"]).read_bytes()).decode()
            except OSError as exc:
                print(f"ZONOS English voice {self.id} unreadable ({exc}); using its Spanish one")
        return self


def _house_voice() -> _Voice:
    """The house voice, exactly as the env + constants (+ the default pack) set it."""
    v = _Voice(_default_pack.id if _default_pack else "builtin",
                  {"en": ZONOS_VOICE_EN or ZONOS_VOICE, "es": ZONOS_VOICE},
                  {lang: ZONOS_CONTROLS.get(lang, ZONOS_CONTROLS["en"]) for lang in BLENDS},
                  {lang: c for lang, c in ZONOS_CONDITIONS.items()},
                  {lang: ZONOS_TILT_DB.get(lang) for lang in BLENDS},
                  dict(_default_pack.kokoro) if _default_pack else {})
    v.tones = dict(_default_pack.tone) if _default_pack else {}
    return v


def _pack_voice(pack, house: _Voice) -> _Voice:
    """Another pack's voice: what it sets, the house voice's for the rest."""
    v = _Voice(pack.id, dict(house.voice), dict(house.controls), dict(house.conditions),
               dict(house.tilt), dict(pack.kokoro))
    for lang, snd in pack.sound.items():
        v.voice[lang] = snd.embedding
        if snd.controls:
            v.controls[lang] = snd.controls
        if snd.conditions is not None:
            v.conditions[lang] = snd.conditions
        if snd.tilt_db is not None:
            v.tilt[lang] = snd.tilt_db
    if "en" in pack.sound and "es" not in pack.sound:   # English only: it speaks Spanish too
        v.voice["es"] = pack.sound["en"].embedding
    v.tones = dict(pack.tone)
    return v


_toned: dict = {}


def _with_tone(v: _Voice, tone: str | None) -> _Voice:
    """v with its controls for this reply kind (the pack's tone: block laid over
    its controls), or v itself when it doesn't tune that kind. Shares v's embedding."""
    over = v.tones.get(tone) if tone else None
    if not over:
        return v
    if (v.id, tone) not in _toned:
        t = copy.copy(v)
        from antigua_core.voices import tone_controls
        t.controls = {lang: {**c, **tone_controls(over, lang)} for lang, c in v.controls.items()}
        _toned[v.id, tone] = t
    return _toned[v.id, tone]


_HOUSE = _house_voice()
VOICES = {_HOUSE.id: _HOUSE}
for _p in _packs.values():
    if _p.id != _HOUSE.id:
        VOICES[_p.id] = _pack_voice(_p, _HOUSE)
if ZONOS_URL and ZONOS_VOICE:
    for _v in VOICES.values():
        if _v.voice.get("es"):
            _v.load()
ZONOS_ON = bool(_HOUSE.emb)   # the house voice speaks ZONOS: the primary


def _vowel_tilt_db(x: np.ndarray, sr: int) -> float | None:
    """dB of 1.5-4 kHz over 100-1000 Hz on voiced frames (vowels), so the
    measure follows the voice's clarity, not how many s sounds the text has."""
    y = np.interp(np.arange(0, len(x) / sr, 1 / 16000), np.arange(len(x)) / sr, x)
    n = (len(y) - 640) // 160
    if n < 5:
        return None
    frames = y[np.arange(640)[None, :] + 160 * np.arange(n)[:, None]]
    frames = frames - frames.mean(axis=1, keepdims=True)
    loud = np.sqrt(np.mean(frames ** 2, axis=1)) >= 0.3 * np.sqrt(np.mean(y ** 2))
    ac = np.fft.irfft(np.abs(np.fft.rfft(frames, 1280)) ** 2)[:, :640]
    voiced = loud & (ac[:, 53:229].max(axis=1) > 0.45 * ac[:, 0])   # a pitch of 70-300 Hz
    if voiced.sum() < 5:
        return None
    p = np.abs(np.fft.rfft(frames[voiced] * np.hanning(640))) ** 2
    f = np.fft.rfftfreq(640, 1 / 16000)
    hi, lo = p[:, (f > 1500) & (f < 4000)].sum(), p[:, (f > 100) & (f < 1000)].sum()
    return float(10 * np.log10(hi / lo)) if hi > 0 and lo > 0 else None


def _match_tilt(x: np.ndarray, sr: int, target_db: float) -> np.ndarray:
    """Shelve a take above ~1.5 kHz so its vowel tilt lands on target_db."""
    tilt = _vowel_tilt_db(x, sr)
    if tilt is None:
        return x
    gain = float(np.clip(target_db - tilt, -ZONOS_TILT_MAX_DB, ZONOS_TILT_MAX_DB))
    f = np.fft.rfftfreq(len(x), 1 / sr)
    shelf = 10 ** (gain / 20 / (1 + np.exp(-(f - 1500) / 300)))
    return np.fft.irfft(np.fft.rfft(x) * shelf, len(x)).astype(np.float32)


# Pauses inside a take: median 0.33 s, but about one gap in fifteen ran past
# 0.8 s (up to 1.24 s) in a day of replies, which sounds like dead air.
# Gaps longer than ZONOS_MAX_PAUSE_S are cut down to ZONOS_KEEP_PAUSE_S.
ZONOS_MAX_PAUSE_S = float(os.environ.get("ZONOS_MAX_PAUSE_S", "0.7"))
ZONOS_KEEP_PAUSE_S = 0.55


def _cap_pauses(x: np.ndarray, sr: int, peak: float) -> np.ndarray:
    hop = int(0.01 * sr)
    n = len(x) // hop
    if n < 3 or not ZONOS_MAX_PAUSE_S:
        return x
    frames = x[:n * hop].reshape(n, hop)
    quiet = np.sqrt(np.mean(frames ** 2, axis=1)) < peak * 0.01   # -40 dB under the peak
    keep = int(ZONOS_KEEP_PAUSE_S / 0.01)
    cuts, run = [], 0
    for i, q in enumerate(np.append(quiet, False)):
        if q:
            run += 1
            continue
        if run * 0.01 > ZONOS_MAX_PAUSE_S:
            start = i - run
            cuts.append(((start + keep // 2) * hop, (i - (keep - keep // 2)) * hop))
        run = 0
    if not cuts:
        return x
    parts, last = [], 0
    for a, b in cuts:
        parts.append(x[last:a])
        last = b
    parts.append(x[last:])
    return np.concatenate(parts)


def _zonos(text: str, lang: str, seed: int | None = None, max_frames: int | None = None,
           v: _Voice | None = None, spans: list | None = None) -> bytes | None:
    """WAV bytes from zonos3-server, loudness-matched, or None (Kokoro then speaks)."""
    v = v or _HOUSE
    body = {"text": text, "speaker_embedding_base64": v.emb.get(lang, ""), "speaker_mode": "embedding",
            "controls": v.controls[lang],
            "seed": ZONOS_SEED if seed is None else seed, "format": "wav", "stream": False}
    if lang in v.conditions:
        body["condition_values"] = v.conditions[lang]
    if spans:
        body["control_spans"] = spans
    if max_frames:
        body["max_tokens"] = max_frames
    try:
        req = urllib.request.Request(ZONOS_URL, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=ZONOS_TIMEOUT_S) as resp:
            x, sr = sf.read(io.BytesIO(resp.read()), dtype="float32")
    except Exception as exc:   # down, slow, 4xx/5xx, bad audio: fall back, never go silent
        print(f"ZONOS failed ({type(exc).__name__}: {exc}); speaking with Kokoro")
        return None
    if x.ndim > 1:
        x = x.mean(axis=1)
    rms = float(np.sqrt(np.mean(x ** 2))) if x.size else 0.0
    if rms < 1e-4:
        print("ZONOS returned silence; speaking with Kokoro")
        return None
    peak = float(np.abs(x).max())
    # Its takes open with 0.3-0.4 s of silence (the codec-silence prefill) and
    # can trail ~0.35 s: trim to Kokoro's ~40 ms lead / ~100 ms tail, so first
    # audio isn't later and chunked replies don't gain gaps.
    voiced = np.nonzero(np.abs(x) > peak * 0.01)[0]   # -40 dB under the peak
    x = x[max(0, voiced[0] - int(0.04 * sr)): voiced[-1] + int(0.10 * sr)]
    x = _cap_pauses(x, sr, peak)
    target = v.tilt.get(lang)
    if target is not None:
        x = _match_tilt(x, sr, target)
        peak = float(np.abs(x).max())
    # Its raw takes peak hot: match the RMS but never past 0.95 full scale.
    rms = float(np.sqrt(np.mean(x ** 2)))   # of the trimmed take: the silence would drag it down
    x = x * min(10 ** (ZONOS_RMS_DBFS / 20) / rms, 0.95 / peak)
    buf = io.BytesIO()
    sf.write(buf, x, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# Yes/no questions end on a rise (2026-12-09). ZONOS reads most questions with
# a statement's falling end (7 of 24 rose, 8 questions x 3 voices). A pitch
# push on the last two words (delivery.pitch 3, a span), rendered with two seeds
# side by side (the server batches 2) keeping the take whose end rises more:
# 20 of 24 rose. When neither take of the pair rises, one more pair is tried.
# Wh-questions ("what are you cooking?") fall in speech too: left alone.
QUESTION_RISE = {"delivery.pitch": 3.0}
QUESTION_RISE_WORDS = 2
QUESTION_RISE_MIN_ST = 0.5   # a take ending this far up counts as rising
QUESTION_ROUNDS = 2          # pairs tried at most (the second only when the first pair fell)
QUESTION_RISE_ON = os.environ.get("ZONOS_QUESTION_RISE", "1") != "0"
_WH = {"en": {"what", "what's", "whats", "when", "where", "where's", "why", "who", "who's", "whom", "whose",
              "which", "how", "how's"},
       "es": {"qué", "que", "cómo", "como", "cuándo", "cuando", "dónde", "donde", "adónde", "quién", "quien",
              "quiénes", "cuál", "cual", "cuáles", "cuánto", "cuánta", "cuántos", "cuántas", "por", "para"}}
_LEAD = {"so", "and", "but", "oh", "okay", "ok", "well", "y", "pero", "pues", "bueno", "ay", "entonces", "o"}
_LAST_SENTENCE_RE = re.compile(r"[^.!?…]*[.!?…]*\s*$")


def _rising_question(text: str, lang: str) -> bool:
    """True when the take ends with a yes/no question."""
    text = text.strip()
    if lang not in _WH or not text.endswith("?"):
        return False
    words = [w.strip("¿¡,;:\"'").lower() for w in _LAST_SENTENCE_RE.search(text).group(0).split()]
    words = [w for w in words if w]
    while words and words[0] in _LEAD:
        words.pop(0)
    return len(words) >= 2 and words[0] not in _WH[lang]


def _rise_spans(text: str) -> list:
    """QUESTION_RISE over the last QUESTION_RISE_WORDS words (character span)."""
    end = len(text.rstrip().rstrip("?"))
    start = end
    for _ in range(QUESTION_RISE_WORDS):
        start = text.rfind(" ", 0, start)
        if start < 0:
            break
    return [{"start": start + 1, "end": end, "controls": dict(QUESTION_RISE)}]


def _zonos_question(text: str, lang: str, v: _Voice) -> bytes | None:
    """Rising takes two at a time; the one whose end rises most. A second pair
    only when neither of the first rose (QUESTION_ROUNDS)."""
    from antigua_core import liveliness
    spans = _rise_spans(text)
    best, best_rise = None, None
    for r in range(QUESTION_ROUNDS):
        takes: list = [None, None]

        def one(i: int, r: int = r, takes: list = takes) -> None:
            takes[i] = _zonos(text, lang, seed=ZONOS_SEED + 2 * r + i, v=v, spans=spans)
        threads = [threading.Thread(target=one, args=(i,)) for i in (0, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for wav in takes:
            if not wav:
                continue
            x, sr = sf.read(io.BytesIO(wav), dtype="float32")
            m = liveliness.measure(x, sr)
            rise = m.end_rise if m else -99.0
            if best is None or rise > best_rise:
                best, best_rise = wav, rise
        if best is None or best_rise >= QUESTION_RISE_MIN_ST:
            break
    return best


# Short English replies: ZONOS3 often babbles on after the words, so each take
# is checked by a small Whisper, cut just after the last word, and retried with
# other seeds; a take that never matches falls back to Kokoro. Checked takes are
# kept on disk, so each short phrase is only checked once per voice and style.
ZONOS_SHORT_TRIES = 4
# No new take after this: a slow short reply is worse than Kokoro (the backup CPU sets more).
ZONOS_SHORT_BUDGET_S = float(os.environ.get("ZONOS_SHORT_BUDGET_S", "1.0"))
ZONOS_SHORT_DIR = Path(os.environ.get("ZONOS_SHORT_DIR", Path(__file__).resolve().parent.parent / "tts_cache_zonos_short"))
_asr = None
_asr_lock = threading.Lock()
_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_SAME = {"ok": "okay", "alright": "allright", "all right": "allright", "percent": "percent", "%": " percent",
         "por ciento": "percent"}


_NUMWORD = re.compile(r"\b(?:%s|hundred|thousand|oh(?=[\s-]+(?:%s)\b))\b" % (
    "|".join(_ONES + _TENS[2:]), "|".join(_ONES[1:10])))


_NUMWORD_ES = re.compile(r"\b(?:uno|una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|trece|catorce"
                         r"|quince|dieci\w+|veinte|veinti\w+|treinta|cuarenta|cincuenta|sesenta|setenta"
                         r"|ochenta|noventa|cien|ciento|\w+cientos|quinientos|mil)\b")


def _canon(s: str) -> str:
    """Skeleton for comparing a text with what Whisper heard: letters only, and
    every number (digits or words) reduced to '#', since Whisper writes
    'eight twenty-six PM' as '8:26 p.m.' or '826pm'. Babble adds words, so it
    still fails the match."""
    s = unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode()   # 'dias' == 'días'
    s = s.replace("%", " percent ")
    for k, v in _SAME.items():
        s = re.sub(rf"\b{re.escape(k)}\b", v, s)
    s = _NUMWORD.sub(" # ", s.replace("-", " "))
    s = _NUMWORD_ES.sub(" # ", s)
    s = re.sub(r"#\s+y\s+(?=#|media\b|cuarto\b)", "# ", s)   # 'treinta y cinco', 'seis y media'
    s = re.sub(r"#\s+(?:media|cuarto)\b", "#", s)
    s = re.sub(r"\d+(?:[:.,]\d+)*", " # ", s)
    s = re.sub(r"(?:#\s*)+", "#", s)                 # 'eight twenty six' -> one '#'
    s = re.sub(r"[^a-z#]", "", s)
    return re.sub(r"([a-z])\1", r"\1", s)            # canceled == cancelled


def _heard_as(heard: str, want: str) -> bool:
    """The checker heard the reply: exactly, or (8+ letters) all but a sound or
    two, since tiny Whisper writes 'Antigua' as 'antiva'. Never more than the
    reply plus two letters, so babble after it still fails."""
    if heard == want:
        return True
    if len(want) < 8 or abs(len(heard) - len(want)) > 2 or heard[:3] != want[:3]:
        return False
    return difflib.SequenceMatcher(None, heard, want).ratio() >= 0.85


# A leading hesitation sound ("Uh, yeah." "Hmm, okay." "Eh, no."): tiny Whisper
# often drops it or writes it as another one ("Huh"), and a take that leaves it
# out is still the reply. Whole words only, so "umbrella" keeps its first syllable.
_HESITATION_RE = re.compile(r"^\s*(?:(?:uh|um|hmm|mmm|mm|erm|er|eh|ah|huh)\b[\s,.!?;:-]*)+",
                            re.IGNORECASE)


def _heard_reply(spoken: str, want: str, want_bare: str) -> bool:
    """The checker heard the reply (`_heard_as` on the canonical forms), also
    when tiny Whisper dropped or respelled a leading hesitation sound: both
    sides are then compared without one. want_bare is the reply's canonical
    form without it (equal to want when the reply has none)."""
    if _heard_as(_canon(spoken), want):
        return True
    return want_bare != want and _heard_as(_canon(_HESITATION_RE.sub("", spoken)), want_bare)


def _words(s: str) -> str:   # kept name for the tests' callers
    return _canon(s)


def _get_asr():
    global _asr
    with _asr_lock:
        if _asr is None:
            try:
                from faster_whisper import WhisperModel
                _asr = WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=2)
            except Exception as exc:   # not installed (the backup), no model: short replies stay Kokoro
                print(f"Short-reply check unavailable ({exc}); short replies use Kokoro")
                _asr = False
        return _asr


def _zonos_short(text: str, lang: str, v: _Voice | None = None) -> bytes | None:
    """A checked ZONOS3 take of a short reply, or None (Kokoro speaks)."""
    if lang not in ("en", "es"):
        return None
    v = v or _HOUSE
    key = hashlib.sha1(json.dumps([v.voice[lang], v.controls.get(lang), v.conditions.get(lang),
                                   v.tilt.get(lang), text]).encode()).hexdigest()[:20]
    path = ZONOS_SHORT_DIR / f"{key}.wav"
    if path.exists():
        return path.read_bytes()
    asr = _get_asr()
    if not asr:
        return None
    want = _canon(text)
    want_bare = _canon(_HESITATION_RE.sub("", text))   # without a leading "Uh," "Hmm,": see _heard_reply
    # Frames are 1/15 s. 6 bytes/s is under the slowest speaking-rate bucket, so this
    # never cuts a real reply, but stops a babbling take early (and cheaply).
    frames = 3 + int(15 * (len(text.encode()) / 6 + 0.8))
    t0 = time.time()
    for i in range(ZONOS_SHORT_TRIES):
        if i and time.time() - t0 > ZONOS_SHORT_BUDGET_S:
            break
        wav = _zonos(text, lang, seed=ZONOS_SEED + i, max_frames=frames, v=v)
        if not wav:
            return None
        x, sr = sf.read(io.BytesIO(wav), dtype="float32")
        x16 = np.interp(np.arange(0, len(x), sr / 16000), np.arange(len(x)), x).astype(np.float32)
        segs, _ = asr.transcribe(x16, beam_size=1, language=lang, word_timestamps=True,
                                 condition_on_previous_text=False, vad_filter=False)
        heard, end, spoken = "", None, ""
        for w in (w for seg in segs for w in (seg.words or [])):
            spoken += " " + w.word
            heard = _canon(spoken)
            if _heard_reply(spoken, want, want_bare):   # the reply is all there: cut any babble after it
                end = w.end
                break
            if len(heard) > len(want) + 2:
                break
        if end is not None:
            x = x[: min(len(x), int((end + 0.20) * sr))]
            buf = io.BytesIO()
            sf.write(buf, x, sr, format="WAV", subtype="PCM_16")
            out = buf.getvalue()
            try:
                ZONOS_SHORT_DIR.mkdir(parents=True, exist_ok=True)
                path.write_bytes(out)
            except OSError:
                pass
            return out
    print(f"ZONOS short reply never matched ({time.time() - t0:.2f}s); Kokoro: {text!r}")
    return None


if ZONOS_ON:   # load the checker now, not on the first short reply
    threading.Thread(target=_get_asr, daemon=True).start()


@app.route("/tts", methods=["POST"])
def tts():
    data = request.get_json(force=True)
    text = data.get("text", "").strip()
    if not text:
        return Response(b"", status=400, mimetype="audio/wav")

    try:
        speed = float(data.get("speed", SPEED))
    except (TypeError, ValueError):
        speed = SPEED
    speed = max(SPEED_MIN, min(SPEED_MAX, speed))
    lang = data.get("lang", "en") if data.get("lang") in BLENDS else "en"

    say = data.get("say") if isinstance(data.get("say"), dict) else {}
    say = {k: v for k, v in say.items() if isinstance(k, str) and isinstance(v, str)}

    v = VOICES.get(data.get("voice") or _HOUSE.id)
    if v is None:
        print(f"TTS: unknown voice {data.get('voice')!r}; the house voice speaks")
        v = _HOUSE
    v = _with_tone(v, data.get("tone") if isinstance(data.get("tone"), str) else None)

    t0 = time.time()
    if ZONOS_ON and v.emb:
        if len(text.split()) < ZONOS_MIN_WORDS:
            wav = _zonos_short(text, lang, v)
        elif QUESTION_RISE_ON and _rising_question(text, lang):
            wav = _zonos_question(text, lang, v)
        else:
            wav = _zonos(text, lang, v=v)
        if wav:
            print(f"TTS: {time.time() - t0:.2f}s {lang} zonos/{v.id} for {len(text)} chars -> {len(wav)} bytes")
            return Response(wav, mimetype="audio/wav", headers={"X-Engine": "zonos", "X-Voice": v.id})

    model = get_model()
    names = []
    samples = _polish(_speak(model, text, _kokoro_style(v, lang), speed, lang, say, names))

    buf = io.BytesIO()
    sf.write(buf, samples, SAMPLE_RATE, format="WAV", subtype="PCM_16")
    wav_bytes = buf.getvalue()

    elapsed = time.time() - t0
    print(f"TTS: {elapsed:.2f}s {lang} speed={speed:.2f} for {len(text)} chars -> {len(wav_bytes)} bytes")

    resp = Response(wav_bytes, mimetype="audio/wav", headers={"X-Voice": v.id})
    if names:
        resp.headers["X-Names"] = "|".join(quote(n) for n in names[:20])
    return resp


@app.route("/voices/forget", methods=["POST"])
def voices_forget():
    """A person removed their voice (antigua_server._forget_cloned_voice): stop
    speaking in it now, without a restart, and empty the short-reply cache."""
    vid = str((request.get_json(force=True, silent=True) or {}).get("voice") or "")
    v = VOICES.pop(vid, None)
    if v is _HOUSE:
        _HOUSE.emb.clear()            # the house voice falls back to Kokoro
        VOICES[vid] = _HOUSE
    for key in [k for k in _toned if k[0] == vid]:
        del _toned[key]
    for f in Path(ZONOS_SHORT_DIR).glob("*"):
        if f.is_file():
            f.unlink(missing_ok=True)
    print(f"TTS: forgot voice {vid!r} ({'house' if v is _HOUSE else 'found' if v else 'unknown'})")
    return {"forgot": vid, "found": v is not None}


@app.route("/voices/reload", methods=["POST"])
def voices_reload():
    """A new pack was built (voice_pack_new.py --session) or a pack's sound changed:
    speak every pack as it is now, without a restart. The house voice keeps the
    sound it started with until antigua-tts restarts (voice_offer.py restarts it
    after a default switch); a request naming the new default by id already
    gets the new sound."""
    try:
        voices.reload()
        fresh = voices.packs()
    except Exception as exc:   # noqa: BLE001 — a bad pack never takes the TTS down
        return {"error": f"{type(exc).__name__}: {exc}"}, 500
    added = []
    for p in fresh.values():
        if p.id == _HOUSE.id:
            continue
        v = _pack_voice(p, _HOUSE)
        if ZONOS_URL and v.voice.get("es"):
            v.load()
        if p.id not in VOICES:
            added.append(p.id)
        VOICES[p.id] = v
    for vid in [vid for vid, v in VOICES.items() if v is not _HOUSE and vid not in fresh]:
        del VOICES[vid]
    _toned.clear()
    for key in [k for k in _styles if k[0] != _HOUSE.id]:
        del _styles[key]
    print(f"TTS: voices reloaded ({', '.join(VOICES)}); new: {', '.join(added) or 'none'}")
    return {"voices": sorted(VOICES), "added": added}


@app.route("/health", methods=["GET"])
def health():
    return {"status": "ok", "model": "kokoro-onnx", "voice": "antigua-blend",
            "g2p": "misaki" if _misaki else "espeak", "blends": BLENDS, "speed": SPEED,
            "front": ({"engine": "zonos3", "url": ZONOS_URL, "voice": Path(ZONOS_VOICE).name,
                       "voice_en": Path(ZONOS_VOICE_EN).name if ZONOS_VOICE_EN else None,
                       "controls": ZONOS_CONTROLS} if ZONOS_ON else None),
            "voices": {vid: {"zonos": bool(v.emb), "kokoro_blend": bool(v.blends), "house": v is _HOUSE}
                       for vid, v in VOICES.items()}}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5500)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--models-dir", type=Path, default=MODELS_DIR)
    parser.add_argument("--g2p", choices=("misaki", "espeak"), default="misaki")
    args = parser.parse_args()
    MODELS_DIR = args.models_dir
    USE_MISAKI = args.g2p == "misaki"

    for lang, word in (("en", "Ready."), ("es", "Lista.")):   # load + warm before traffic
        _speak(get_model(), word, _voices[lang], SPEED, lang)
    print(f"Starting Kokoro TTS server on {args.host}:{args.port}")
    app.run(host=args.host, port=args.port, threaded=True)
