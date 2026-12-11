"""A new voice, from recordings to "want to switch to it?" (2026-12-07).

When a "train my voice" recording session finishes (voice_record.py), this:

1. builds the pack in the background: voice_pack_new.py --session, which picks
   the passed takes, copies the house's personality, matches pitch and tilt to
   the recordings (voice_match.py) and restarts antigua-zonos;
2. has the TTS server load it (/voices/reload) and the backup get it
   (deploy_fallback.sh --voices-only);
3. asks once, on the kitchen speaker and in the new voice: "Your new voice,
   Ana, is ready. Would you like to switch to it?" The kitchen bridge plays it
   (MQTT antigua/ask) and opens the mic for the answer without the wake word.

The answer (user decisions 2026-12-07):
- yes: the new voice becomes the HOUSE voice (default: true), alerts included;
- no, "maybe later", anything else or silence: it is never offered again. The
  voice stays available by name ("use Ana's voice from now on").

It only asks 08:00-21:30, and not while a recording session is running; until
it has asked, it tries again every half minute.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import voices

log = logging.getLogger("antigua_core")

ASK_TOPIC = "antigua/ask"
ACK_TOPIC = "antigua/ask_ack"
ANSWER_TTL_S = 45          # the bridge's answer window is ~10 s; the turn itself takes a few more
ACK_WAIT_S = 6
TICK_S = 30
ASK_HOURS = (8.0, 21.5)    # 08:00-21:30, local
BUILD_TIMEOUT_S = 1800
TTS_RESTART_DELAY_S = 30   # after a default switch: let the "Done!" play first

SAY = {
    "en": {
        "offer": "Your new voice, {name}, is ready. Would you like to switch to it?",
        "yes": "Done! From now on, this is how I sound.",
        "no": "Okay, I'll keep this voice. If you change your mind, just say, use {name}'s voice from now on.",
        "later": "No problem. Whenever you want it, just say, use {name}'s voice from now on.",
        "default_done": "Okay, {name}'s voice is my voice now.",
        "default_already": "I'm already using {name}'s voice.",
    },
    "es": {
        "offer": "Tu nueva voz, {name}, ya está lista. ¿Quieres que me cambie a ella?",
        "yes": "¡Listo! De ahora en adelante, así sueno yo.",
        "no": "Va, me quedo con esta voz. Si cambias de opinión, nomás di: usa la voz de {name} desde ahora.",
        "later": "Sale. Cuando la quieras, nomás di: usa la voz de {name} desde ahora.",
        "default_done": "Listo, ahora hablo con la voz de {name}.",
        "default_already": "Ya estoy usando la voz de {name}.",
    },
}

_LATER_RE = re.compile(
    r"\b(?:later|maybe|not\s+(?:now|yet|today|right\s+now)|another\s+time|some\s+other\s+time|ask\s+me\s+"
    r"(?:later|again|tomorrow)|let\s+me\s+think|i'?ll\s+think|after|tomorrow|despu[eé]s|luego|m[aá]s\s+tarde"
    r"|ahorita\s+no|otro\s+d[ií]a|quiz[aá]s?|tal\s+vez|lo\s+pienso|ma[nñ]ana)\b", re.I)
_NO_RE = re.compile(
    r"^\W*(?:no|nope|nah|no\s+thanks?|no\s+thank\s+you|no\s+gracias|keep\s+(?:it|this|the\s+(?:old|same|current)"
    r"(?:\s+one|\s+voice)?)|don'?t|i\s+don'?t|never\s*mind|d[eé]jala?|as[ií]\s+est[aá]\s+bien|mejor\s+no)\b", re.I)
_YES_RE = re.compile(
    r"\b(?:yes|yeah|yep|yup|sure|ok(?:ay)?|please|do\s+it|go\s+ahead|switch|let'?s\s+(?:do\s+it|hear\s+it|go)"
    r"|absolutely|definitely|of\s+course|why\s+not|sounds\s+good|s[ií]|claro|dale|[oó]rale|sale|va|por\s+favor"
    r"|c[aá]mbia(?:te|la)?|ándale|andale)\b", re.I)


def classify(text: str) -> str | None:
    """yes | no | later, or None when it isn't an answer to the offer."""
    s = (text or "").strip().lower()
    if not s:
        return None
    if _LATER_RE.search(s):
        return "later"
    if _NO_RE.search(s):
        return "no"
    if _YES_RE.search(s) and len(s.split()) <= 8:
        return "yes"
    return None


def say(lang: str, key: str, **kw) -> str:
    return SAY["es" if lang == "es" else "en"][key].format(**kw)


def set_default(pack_id: str, root: Path | None = None) -> list[str]:
    """Mark pack_id the house voice in every voice.yaml (comments kept; the old
    file is kept as voice.yaml.bak-<time>-default). The packs it changed."""
    root = root or voices.VOICES_DIR
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    changed = []
    for pack in voices.packs().values():
        if pack.path is None:
            continue
        f = pack.path / "voice.yaml"
        text = f.read_text()
        want = "true" if pack.id == pack_id else "false"
        new, n = re.subn(r"(?m)^default:\s*\S+\s*$", f"default: {want}", text)
        if n == 0:
            new = text.rstrip("\n") + f"\ndefault: {want}\n"
        if new != text:
            shutil.copyfile(f, f.with_name(f"voice.yaml.bak-{stamp}-default"))
            f.write_text(new)
            changed.append(pack.id)
    voices.reload()
    return changed


class VoiceOffers:
    def __init__(self, data_dir: Path, repo: Path, audio_out: Path, *,
                 synthesize: Callable[..., str | None], audio_url: Callable[[str], str],
                 publish: Callable[[str, dict], None], tts_base: str,
                 clear_prompt: Callable[[], None], busy: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.time, run=subprocess.run, background: bool = True):
        self.path = Path(data_dir) / "voice_offers.json"
        self.repo, self.audio_out = Path(repo), Path(audio_out)
        self.synthesize, self.audio_url, self.publish = synthesize, audio_url, publish
        self.tts_base, self.clear_prompt, self.busy = tts_base.rstrip("/"), clear_prompt, busy
        self.clock, self.run, self.background = clock, run, background
        self._lock = threading.RLock()
        self._ack: dict[str, dict | None] = {}
        self._ack_ev: dict[str, threading.Event] = {}
        self._waiting: dict[str, dict] = {}     # conversation id -> {"pack", "expires"}
        try:
            self.offers: dict[str, dict] = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.offers = {}

    # ── state ───────────────────────────────────────────────────────────

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.offers, indent=2, ensure_ascii=False))
        tmp.replace(self.path)

    def _spawn(self, fn, *args, name: str) -> None:
        if self.background:
            threading.Thread(target=fn, args=args, daemon=True, name=name).start()
        else:
            fn(*args)

    def start(self) -> None:
        """The asking loop (a daemon thread)."""
        def loop():
            while True:
                time.sleep(TICK_S)
                try:
                    self.tick()
                except Exception:   # noqa: BLE001 — never kill the loop
                    log.exception("Voice offer: tick failed")
        threading.Thread(target=loop, daemon=True, name="voice-offer").start()

    # ── 1. build ────────────────────────────────────────────────────────

    def session_finished(self, folder: Path, lang: str = "en") -> None:
        """voice_record.py: a session was finished with consent. Build its pack."""
        self._spawn(self._build, Path(folder), lang, name="voice-build")

    def _build(self, folder: Path, lang: str) -> None:
        log.info("Voice offer: building a voice pack from %s", folder.name)
        t0 = self.clock()
        try:
            r = self.run([str(self.repo / "venv" / "bin" / "python3"),
                          str(self.repo / "server" / "scripts" / "voice_pack_new.py"), "--session", str(folder)],
                         capture_output=True, text=True, timeout=BUILD_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.error("Voice offer: build failed to run: %s", e)
            return
        if r.returncode != 0:
            log.error("Voice offer: build of %s failed (%s): %s", folder.name, r.returncode,
                      (r.stderr or r.stdout)[-2000:])
            return
        try:
            done = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            log.error("Voice offer: build printed no result: %s", r.stdout[-1000:])
            return
        for line in r.stdout.splitlines():
            if line.startswith(("en:", "es:", "  ")):
                log.info("Voice offer: %s", line.strip())
        log.info("Voice offer: pack %s (%s) built in %.0f s", done["pack"], done["name"], self.clock() - t0)
        self._load_everywhere()
        with self._lock:
            self.offers[done["pack"]] = {"name": done["name"], "lang": lang, "session": folder.name,
                                         "ready_at": int(self.clock()), "asked_at": None, "answer": None}
            self._save()
        self._spawn(self.tick, name="voice-offer-now")

    def _load_everywhere(self) -> None:
        voices.reload()
        self.clear_prompt()
        try:
            req = urllib.request.Request(self.tts_base + "/voices/reload", b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                log.info("Voice offer: TTS %s", resp.read().decode()[:200])
        except OSError as e:
            log.warning("Voice offer: TTS reload failed (%s); restart antigua-tts", e)
        self._spawn(self._sync_backup, name="voice-backup-sync")

    def _sync_backup(self) -> None:
        script = self.repo / "server" / "scripts" / "deploy_fallback.sh"
        try:
            r = self.run([str(script), "--voices-only"], capture_output=True, text=True, timeout=300)
            if r.returncode:
                log.warning("Voice offer: backup voice sync failed: %s", (r.stderr or r.stdout)[-500:])
            else:
                log.info("Voice offer: backup has the voices")
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("Voice offer: backup voice sync didn't run: %s", e)

    # ── 2. ask ──────────────────────────────────────────────────────────

    def _hour_ok(self) -> bool:
        t = datetime.fromtimestamp(self.clock())
        h = t.hour + t.minute / 60
        return ASK_HOURS[0] <= h < ASK_HOURS[1]

    def tick(self) -> None:
        with self._lock:
            now = self.clock()
            for conv, w in list(self._waiting.items()):
                if now > w["expires"]:
                    del self._waiting[conv]
                    self._answered(w["pack"], "none")
            todo = [pid for pid, o in self.offers.items() if not o.get("asked_at")]
        if not todo or not self._hour_ok() or self.busy():
            return
        pid = todo[0]
        if pid not in voices.packs():
            with self._lock:
                self._answered(pid, "gone")
            return
        self.ask(pid)

    def ask(self, pid: str) -> bool:
        o = self.offers[pid]
        text = say(o["lang"], "offer", name=o["name"])
        wav = self.synthesize(text, o["lang"], voice=pid)
        if not wav:
            log.warning("Voice offer: couldn't synthesize the offer for %s", pid)
            return False
        conv = "offer-" + uuid.uuid4().hex[:12]
        ev = self._ack_ev[conv] = threading.Event()
        self.publish(ASK_TOPIC, {"id": conv, "conversation_id": conv, "text": text,
                                 "audio_url": self.audio_url(wav), "answer_window_s": 10})
        ev.wait(ACK_WAIT_S)
        ack = self._ack.pop(conv, None)
        self._ack_ev.pop(conv, None)
        if not (ack and ack.get("accepted")):
            log.info("Voice offer: the kitchen can't ask now (%s); trying again later",
                     (ack or {}).get("why", "no answer from the bridge"))
            return False
        with self._lock:
            o["asked_at"] = int(self.clock())
            self._waiting[conv] = {"pack": pid, "expires": self.clock() + ANSWER_TTL_S}
            self._save()
        log.info("Voice offer: asked about %s (%s)", pid, conv)
        return True

    def on_ack(self, payload: dict) -> None:
        """MQTT antigua/ask_ack from the bridge: {id, accepted, why}."""
        conv = str(payload.get("id") or "")
        ev = self._ack_ev.get(conv)
        if ev is not None:
            self._ack[conv] = payload
            ev.set()

    # ── 3. the answer ───────────────────────────────────────────────────

    def answer(self, conversation_id: str, *texts: str) -> tuple[str, str] | None:
        """The turn right after the offer: (reply, lang), or None when this
        conversation isn't waiting on an offer. Whatever was said, the offer is
        over: a reply that isn't yes/no/later is routed as usual (None)."""
        with self._lock:
            w = self._waiting.pop(conversation_id, None)
        if w is None:
            return None
        pid = w["pack"]
        o = self.offers.get(pid, {})
        kind = next((k for k in map(classify, texts) if k), None)
        with self._lock:
            self._answered(pid, kind or "other")
        if kind is None:
            return None
        lang = o.get("lang", "en")
        if kind == "yes":
            self.make_default(pid)
        return say(lang, kind, name=o.get("name", pid)), lang

    def _answered(self, pid: str, kind: str) -> None:
        o = self.offers.setdefault(pid, {})
        o["answer"], o["answered_at"] = kind, int(self.clock())
        o.setdefault("asked_at", None)
        if not o["asked_at"]:
            o["asked_at"] = int(self.clock())       # "never ask again" (user decision 2026-12-07)
        self._save()
        log.info("Voice offer: %s -> %s", pid, kind)

    # ── the house voice ─────────────────────────────────────────────────

    def make_default(self, pid: str) -> None:
        """pid becomes the house voice: voice.yaml defaults, the old voice's
        replies parked (the house's cache keys carry no voice id), packs reloaded
        here and in the TTS, then antigua-tts restarted and the backup synced."""
        old = voices.default()
        new = voices.packs()[pid]
        set_default(pid)
        voices.set_active(None)
        for p in list(voices.packs().values()):   # a re-recording of the same person retires the old pack
            if p.id != pid and p.person.lower() == new.person.lower() and p.path is not None:
                dst = p.path.with_name(f"_retired_{p.id}_{datetime.now():%Y%m%d-%H%M}")
                p.path.rename(dst)
                log.info("Voice offer: retired %s's older voice %s -> %s", new.person, p.id, dst.name)
        voices.reload()
        parked = self.audio_out.parent / "tts_cache_parked" / datetime.now().strftime("%Y%m%d-%H%M%S")
        moved = 0
        for f in self.audio_out.glob("cache_*.wav"):
            parked.mkdir(parents=True, exist_ok=True)
            f.rename(parked / f.name)
            moved += 1
        log.warning("Voice offer: house voice %s -> %s (%d cached replies parked in %s)",
                    old.id, pid, moved, parked if moved else "-")
        self._load_everywhere()
        self._spawn(self._restart_tts, name="voice-tts-restart")

    def _restart_tts(self) -> None:
        time.sleep(TTS_RESTART_DELAY_S if self.background else 0)
        try:
            self.run(["systemctl", "restart", "antigua-tts"], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("Voice offer: antigua-tts restart failed: %s", e)

    def default_by_voice(self, name: str, lang: str) -> str | None:
        """"Use Ana's voice from now on": the reply, or None for no such pack."""
        pack = voices.find(name)
        if pack is None:
            return None
        if pack.id == voices.default().id:
            voices.set_active(None)
            return say(lang, "default_already", name=pack.name)
        with self._lock:
            if pack.id in self.offers:
                self._answered(pack.id, "yes_later")
        self.make_default(pack.id)
        return say(lang, "default_done", name=pack.name)
