"""'Train my voice': recording someone so Antigua can speak in their voice
(user decision 2026-12-06; the speaker-ID session is "improve voice
recognition", voice_training.py).

The person stands facing the kitchen mic, a foot or two away, and reads off
their phone. "Alexa, train my voice" puts a QR code on the display; it opens a
page served by the phone listener (phone_http, LAN only, a one-time token in
the link). Start and Stop on that page drive the kitchen mic: the server
publishes antigua/voice_take, the kitchen bridge records ("take" mode, no
wake word, no endpointing) and posts the clip back to /voice_take. Each take
is checked (loudness, clipping, background noise, words heard) and the page
says "Got it" or what to fix.

Recordings stay on this host (data/voice_recordings/<id>/, git-ignored).
Building the voice pack from them is voice_pack_new.py.

The kitchen mic is 16 kHz and runs the reSpeaker's own processing, so a
clone from it is the open question: the first sessions are the pilot.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import threading
import time
import unicodedata
import uuid
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import voice_script

log = logging.getLogger("antigua_core")

TAKE_TOPIC = "antigua/voice_take"
SESSION_TTL_S = 2 * 3600           # an idle session (and its link) ends after this
TAKE_WAIT_S = 12                   # Stop, and no clip from the bridge by then: say so

# Checks. Kitchen-mic levels; the pilot sessions tune these (they're logged).
MIN_SPEECH_S = 2.0
FREE_MIN_SPEECH_S = 30.0
QUIET_DBFS = -38.0                 # speech level below this: come closer
CLIP_FRACTION = 0.001              # share of samples at full scale: too loud
MIN_SNR_DB = 15.0                  # speech vs the room between words
MIN_WORDS = 0.7                    # share of the passage's words heard

SAY = {
    "start": ("Sure! Scan the QR code on the screen with your phone, then stand facing the mic, "
              "about a foot away. Your phone will walk you through the rest.",
              "¡Claro! Escanea el código QR de la pantalla con tu celular y párate frente al "
              "micrófono, como a treinta centímetros. Tu celular te va a ir guiando."),
    "busy": ("Someone's already recording their voice. Let them finish first.",
             "Alguien ya está grabando su voz. Deja que termine primero."),
    "unavailable": ("Training my voice needs the main server, and it's down right now. Try again "
                    "in a little while.",
                    "Entrenar mi voz necesita el servidor principal, y ahorita no está. Intenta "
                    "en un ratito."),
}
CARD = {
    "scan": ("Train my voice", "Entrena mi voz"),
    "scan_sub": ("Scan with your phone, then stand facing the mic, about a foot away.",
                 "Escanéalo con tu celular y párate frente al micrófono, como a treinta "
                 "centímetros."),
    "taking": ("Recording {name}'s voice", "Grabando la voz de {name}"),
    "taking_anon": ("Recording a voice", "Grabando una voz"),
    "taking_sub": ("Passage {n} of {total}. Please keep the room quiet.",
                   "Pasaje {n} de {total}. Por favor, guarden silencio."),
}


def say(lang: str, key: str, **kw) -> str:
    en, es = SAY[key]
    return (es if lang == "es" else en).format(**kw)


def _card_text(lang: str, key: str, **kw) -> str:
    en, es = CARD[key]
    return (es if lang == "es" else en).format(**kw)


# ── The checks ──────────────────────────────────────────────────────────────

def _words(text: str) -> list[str]:
    t = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z]+", t)


def words_heard(script: str, heard: str) -> float:
    """Share of the passage's words in the transcript (as a multiset, so a
    passage read twice counts each word as often as it's in the script).
    Digits are skipped on both sides: "seventy-two" may come back as 72."""
    want, got = _words(script), _words(heard)
    if not want:
        return 1.0
    pool: dict[str, int] = {}
    for w in got:
        pool[w] = pool.get(w, 0) + 1
    hit = 0
    for w in want:
        if pool.get(w, 0) > 0:
            pool[w] -= 1
            hit += 1
    return hit / len(want)


def levels(path: str) -> dict:
    """Loudness, clipping and the room between words, from the 16-bit wav."""
    import numpy as np
    with wave.open(path, "rb") as w:
        sr = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() > 1:
            a = a.reshape(-1, w.getnchannels())[:, 0]
    if a.size < sr // 2:
        return {"dur_s": a.size / max(sr, 1), "speech_db": -120.0, "room_db": -120.0,
                "snr_db": 0.0, "clip": 0.0}
    frame = int(sr * 0.03)
    f = a[: a.size // frame * frame].astype(np.float32).reshape(-1, frame)
    rms = np.sqrt((f ** 2).mean(axis=1)) + 1e-3
    db = 20 * np.log10(rms / 32768.0)
    speech, room = float(np.percentile(db, 90)), float(np.percentile(db, 10))
    return {"dur_s": round(a.size / sr, 2), "speech_db": round(speech, 1),
            "room_db": round(room, 1), "snr_db": round(speech - room, 1),
            "clip": round(float((np.abs(a.astype(np.int32)) >= 32000).mean()), 5)}


def verdict(p: voice_script.Passage, lv: dict, speech_s: float, heard_share: float | None) -> str:
    """"ok", or why to record it again."""
    if speech_s < MIN_SPEECH_S:
        return "nothing"
    if lv["speech_db"] < QUIET_DBFS:
        return "quiet"
    if lv["clip"] > CLIP_FRACTION:
        return "loud"
    if lv["snr_db"] < MIN_SNR_DB:
        return "noisy"
    if p.kind == "free":
        return "short" if speech_s < FREE_MIN_SPEECH_S else "ok"
    if heard_share is not None and heard_share < MIN_WORDS:
        return "words"
    return "ok"


# ── A session ───────────────────────────────────────────────────────────────

@dataclass
class Session:
    token: str
    lang: str                       # the page's language (the spoken request's)
    speaker: str | None = None      # who speaker ID heard ask, if anyone
    name: str = ""
    langs: str = ""                 # "en" | "es" | "both", chosen on the phone
    consent_at: str = ""
    plan: list[str] = field(default_factory=list)
    pos: int = 0
    status: str = "intro"           # intro | ready | recording | checking | checked | done
    take_id: str = ""
    take_started: float = 0.0
    stop_at: float = 0.0
    result: dict = field(default_factory=dict)
    takes: dict = field(default_factory=dict)   # passage id -> its last check
    dir: str = ""
    connected: bool = False
    touched: float = field(default_factory=time.time)

    @property
    def passage(self) -> voice_script.Passage | None:
        return voice_script.BY_ID.get(self.plan[self.pos]) if 0 <= self.pos < len(self.plan) else None


class Recorder:
    """One recording session at a time (one kitchen mic)."""

    def __init__(self, data_dir: Path, publish: Callable[[str, dict], None],
                 analyze: Callable[[str], dict], transcribe: Callable[[str, str], str],
                 show_card: Callable[[dict | None], None], link: Callable[[str], str],
                 clock: Callable[[], float] = time.time):
        self.root = Path(data_dir) / "voice_recordings"
        self.publish, self.analyze, self.transcribe = publish, analyze, transcribe
        self.show_card, self.link, self.clock = show_card, link, clock
        self._s: Session | None = None
        self._lock = threading.RLock()
        # (session folder, language) once a session with consent is finished:
        # voice_offer.py builds the voice and offers it (2026-12-07).
        self.on_finished: Callable[[Path, str], None] | None = None

    # The spoken side ─────────────────────────────────────────────────────

    def active(self) -> Session | None:
        s = self._s
        if s and self.clock() - s.touched > SESSION_TTL_S:
            log.info("Voice recording: session %s timed out", s.token[:4])
            self._end(s)
            s = None
        return s

    def begin(self, lang: str, speaker: str | None) -> str:
        """"Train my voice": a new session and its QR on the display. The
        reply to speak."""
        with self._lock:
            s = self.active()
            if s is not None and s.status in ("recording", "checking"):
                return say(lang, "busy")
            if s is not None:
                self._end(s, clear=False)
            token = secrets.token_urlsafe(9)
            self._s = Session(token=token, lang="es" if lang == "es" else "en", speaker=speaker,
                              name=speaker or "", touched=self.clock())
            self.show_card(self._card(self._s))
            log.info("Voice recording: session %s started (%s, %s)", token[:4], lang, speaker or "?")
            return say(lang, "start")

    # The phone side ──────────────────────────────────────────────────────

    def handle(self, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
        """phone_http hands over every /rec/... request: (status, content type, body)."""
        m = re.fullmatch(r"/rec/([A-Za-z0-9_-]{8,20})(?:/([a-z]+))?/?", path)
        if path.startswith("/rec/font/"):
            return self._font(path.rsplit("/", 1)[-1])
        if not m:
            return 404, "text/plain", b"not found"
        token, action = m.group(1), m.group(2) or ""
        with self._lock:
            s = self.active()
            if s is None or not secrets.compare_digest(s.token, token):
                if method == "GET" and not action:
                    return 410, "text/html; charset=utf-8", _gone_page()
                return 410, "application/json", json.dumps({"error": "expired"}).encode()
            s.touched = self.clock()
            if method == "GET" and not action:
                if not s.connected:
                    s.connected = True
                    self.show_card(self._card(s))
                from .voice_record_page import page
                return 200, "text/html; charset=utf-8", page(s.token, s.lang).encode()
            if method == "GET" and action == "state":
                self._check_overdue(s)
                return 200, "application/json", json.dumps(self._state(s)).encode()
            if method != "POST":
                return 405, "text/plain", b"method not allowed"
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                data = {}
            err = self._act(s, action, data if isinstance(data, dict) else {})
            if err:
                return 409, "application/json", json.dumps({"error": err, **self._state(s)}).encode()
            return 200, "application/json", json.dumps(self._state(s)).encode()

    def _act(self, s: Session, action: str, data: dict) -> str | None:
        if action == "begin":
            name = re.sub(r"[^A-Za-zÀ-ÿ' -]", "", str(data.get("name") or "")).strip()[:40]
            langs = data.get("langs") if data.get("langs") in ("en", "es", "both") else "both"
            if not name or not data.get("consent"):
                return "name_and_consent"
            s.name, s.langs, s.consent_at = name, langs, time.strftime("%Y-%m-%dT%H:%M:%S")
            if data.get("ui") in ("en", "es"):
                s.lang = data["ui"]
            s.plan, s.pos, s.status = voice_script.plan(langs), 0, "ready"
            slug = re.sub(r"[^a-z0-9]+", "_", _ascii(name).lower()).strip("_") or "voice"
            folder = self.root / f"{slug}_{time.strftime('%Y%m%d_%H%M%S')}"
            folder.mkdir(parents=True, exist_ok=True)
            s.dir = str(folder)
            self._save_meta(s)
            log.info("Voice recording: %s, %s, %d passages -> %s", name, langs, len(s.plan), folder)
        elif action == "start":
            if s.status not in ("ready", "checked") or s.passage is None:
                return "not_ready"
            s.take_id = uuid.uuid4().hex[:10]
            s.take_started, s.stop_at, s.result = self.clock(), 0.0, {}
            s.status = "recording"
            self.publish(TAKE_TOPIC, {"action": "start", "id": s.take_id, "max_s": s.passage.max_s})
        elif action == "stop":
            if s.status != "recording":
                return "not_recording"
            s.status, s.stop_at = "checking", self.clock()
            self.publish(TAKE_TOPIC, {"action": "stop", "id": s.take_id})
        elif action == "next":
            if s.status not in ("checked", "ready"):
                return "not_ready"
            s.pos += 1
            s.status, s.result = ("done" if s.pos >= len(s.plan) else "ready"), {}
            if s.status == "done":
                self._save_meta(s)
        elif action == "redo":
            if s.status != "checked":
                return "not_checked"
            s.status, s.result = "ready", {}
        elif action == "goto":
            i = data.get("pos")
            if not isinstance(i, int) or not 0 <= i < len(s.plan) or s.status in ("recording", "checking"):
                return "bad_pos"
            s.pos, s.status, s.result = i, "ready", {}
        elif action == "finish":
            if s.status in ("recording", "checking"):
                return "busy"
            s.status = "done"
            self._save_meta(s)
            if self.on_finished and s.dir and s.consent_at and any(
                    t.get("verdict") == "ok" for t in s.takes.values()):
                self.on_finished(Path(s.dir), s.lang)
        elif action == "close":
            self._end(s)
            return None
        else:
            return "unknown_action"
        if self._s is s:
            self.show_card(self._card(s))
        return None

    # The bridge's clip ───────────────────────────────────────────────────

    def take_arrived(self, take_id: str, wav: str) -> bool:
        """The kitchen bridge posts the recording of a take (on Stop, or at
        the passage's time limit). Checked in a thread; the page polls."""
        with self._lock:
            s = self.active()
            if s is None or s.take_id != take_id or s.status not in ("recording", "checking"):
                log.info("Voice recording: stray take %s ignored", take_id)
                return False
            p = s.passage
            dst = Path(s.dir) / f"{p.id}.wav"
            shutil.copyfile(wav, dst)
            s.status = "checking"
        threading.Thread(target=self._check, args=(s, take_id, p, str(dst)), daemon=True,
                         name="voice-take-check").start()
        return True

    def _check(self, s: Session, take_id: str, p: voice_script.Passage, path: str) -> None:
        try:
            lv = levels(path)
            speech_s = float((self.analyze(path) or {}).get("speech_s") or 0.0)
            heard_share, heard = None, ""
            if p.kind == "read" and speech_s >= MIN_SPEECH_S:
                heard = self.transcribe(path, p.lang) or ""
                script = p.text
                if p.id in ("EN5", "ES5") and lv["dur_s"] > 20:
                    script = p.text + " " + p.text      # read twice
                heard_share = round(words_heard(script, heard), 2)
            why = verdict(p, lv, speech_s, heard_share)
            result = {**lv, "speech_s": round(speech_s, 1), "words": heard_share, "verdict": why}
        except Exception:   # noqa: BLE001 — a failed check is a redo, never a stuck page
            log.exception("Voice recording: check failed")
            result = {"verdict": "error"}
        log.info("Voice recording: %s %s -> %s", p.id, take_id, result)
        with self._lock:
            if self._s is not s or s.take_id != take_id:
                return
            s.result, s.status = result, "checked"
            s.takes[p.id] = {**result, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            self._save_meta(s)
            self.show_card(self._card(s))

    def _check_overdue(self, s: Session) -> None:
        if s.status == "checking" and s.stop_at and self.clock() - s.stop_at > TAKE_WAIT_S:
            log.warning("Voice recording: no clip from the bridge for take %s", s.take_id)
            s.status, s.result = "checked", {"verdict": "no_clip"}

    # Bits ────────────────────────────────────────────────────────────────

    def _state(self, s: Session) -> dict:
        p = s.passage
        return {
            "status": s.status, "lang": s.lang, "name": s.name, "langs": s.langs,
            "pos": s.pos, "total": len(s.plan),
            "done": [i for i, pid in enumerate(s.plan) if s.takes.get(pid, {}).get("verdict") == "ok"],
            "passage": None if p is None else {"id": p.id, "lang": p.lang, "tone": p.tone,
                                                "how": p.how, "text": p.text, "kind": p.kind,
                                                "max_s": p.max_s},
            "elapsed": round(self.clock() - s.take_started, 1) if s.status == "recording" else 0,
            "result": s.result,
            "next_tone": (voice_script.BY_ID[s.plan[s.pos + 1]].tone
                          if s.pos + 1 < len(s.plan) else ""),
        }

    def _card(self, s: Session) -> dict:
        L = s.lang
        if s.status == "intro" or not s.plan:
            step = {"stage": "scan", "prompt": _card_text(L, "scan"),
                    "sub": _card_text(L, "scan_sub"), "qr": self.link(s.token)}
        else:
            step = {"stage": "take",
                    "prompt": (_card_text(L, "taking", name=s.name) if s.name
                               else _card_text(L, "taking_anon")),
                    "sub": _card_text(L, "taking_sub", n=min(s.pos + 1, len(s.plan)), total=len(s.plan)),
                    "recording": s.status == "recording"}
        return {"kind": "voice_training", "name": s.name, "lang": L, "step": step}

    def _save_meta(self, s: Session) -> None:
        if not s.dir:
            return
        meta = {"name": s.name, "lang": s.lang, "langs": s.langs, "consent": {"by": s.name, "at": s.consent_at},
                "asked_by_voice": s.speaker, "takes": s.takes, "finished": s.status == "done"}
        try:
            (Path(s.dir) / "session.json").write_text(json.dumps(meta, indent=2))
        except OSError as e:
            log.warning("Voice recording: can't save session.json: %s", e)

    def _end(self, s: Session, clear: bool = True) -> None:
        if s.status == "recording":
            self.publish(TAKE_TOPIC, {"action": "stop", "id": s.take_id, "discard": True})
        self._save_meta(s)
        if self._s is s:
            self._s = None
        if clear:
            self.show_card(None)

    @staticmethod
    def _font(name: str) -> tuple[int, str, bytes]:
        fonts = Path(__file__).parent / "web_fonts"
        if name not in ("AtkinsonHyperlegibleNext.woff2", "MonaSans.woff2"):
            return 404, "text/plain", b"not found"
        try:
            return 200, "font/woff2", (fonts / name).read_bytes()
        except OSError:
            return 404, "text/plain", b"not found"


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def _gone_page() -> bytes:
    return ("<!doctype html><meta name=viewport content='width=device-width'>"
            "<body style='font:18px system-ui;padding:40px 24px;background:#F2ECE2;color:#2A2521'>"
            "<h2>This link has ended.</h2><p>Say “Alexa, train my voice” to get a new code.</p>"
            "<p lang=es>Di «Alexa, entrena mi voz» para un código nuevo.</p>").encode()
