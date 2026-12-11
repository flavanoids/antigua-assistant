"""Learned name pronunciations, so she says Beyoncé "bee-ON-say".

The TTS server reports (X-Names) the proper names misaki had to guess. We look
each one up once, in the background, on English Wikipedia: article leads give a
pronunciation guide ({{IPAc-en|...}} for how English speakers say it, or
{{IPA|es|...}} etc. in the person's own language). The guide is turned into
Kokoro/misaki phonemes and kept in DATA_DIR/pronunciations.json; synthesize()
sends the entries a reply needs as the TTS request's "say". A brand-new name
can be wrong the first time it's spoken and is right from then on.

Spanish names never need this: the TTS server says them in Spanish itself
(names_es.py), ahead of anything learned here. Hand-made fixes live in
/etc/antigua/tts_say.json on each TTS host and win over both.
"""

import json
import logging
import re
import threading
import time
from collections import deque
from pathlib import Path

import requests

from . import settings
from .knowledge import _UA

log = logging.getLogger("antigua_core")

_API = "https://en.wikipedia.org/w/api.php"
_GAP_S = 3.0              # between lookups: Wikimedia 429s quick bursts
_DAILY_CAP = 150
_MISS_RETRY_S = 30 * 86400
_QUEUE_MAX = 50

# Kokoro's phoneme vocabulary (kokoro-onnx tokenizer); anything else is dropped.
_VOCAB = set(" AIOQSTWYabcdefhijklmnopqrstuvwxyzæçðøŋœɐɑɒɔɕɖəɚɛɜɟɡɣɤɥɨɪɯɰɲɳɴɸɹɻɽɾʁʂʃʈʊʋʌʎʒʔʝ"
             "ʣʤʥʦʧʨʰʲˈˌːβθχᵊᵝᵻ")

# Wikipedia's English IPA (diaphonemic, as {{IPAc-en}} writes it) → misaki US.
_EN = [("əːr", "ɜɹ"), ("ɜːr", "ɜɹ"), ("ɪər", "ɪɹ"), ("ɛər", "ɛɹ"), ("ʊər", "ʊɹ"),
       ("ɑːr", "ɑɹ"), ("ɔːr", "ɔɹ"), ("eɪ", "A"), ("aɪ", "I"), ("oʊ", "O"), ("aʊ", "W"),
       ("ɔɪ", "Y"), ("tʃ", "ʧ"), ("dʒ", "ʤ"), ("iː", "i"), ("uː", "u"), ("ɑː", "ɑ"),
       ("ɔː", "ɔ"), ("ɒ", "ɑ"), ("ɝ", "ɜɹ"), ("ɚ", "əɹ"), ("r", "ɹ"), ("g", "ɡ"),
       ("'", "ˈ"), ("ː", "")]
# Another language's IPA: keep its sounds, fold the spellings Kokoro lacks.
_NATIVE = [("t͡ʃ", "ʧ"), ("d͡ʒ", "ʤ"), ("t͡s", "ʦ"), ("tʃ", "ʧ"), ("dʒ", "ʤ"), ("ts", "ʦ"),
           ("g", "ɡ"), ("ʑ", "ʒ"), ("ɫ", "l"), ("r", "ɾ")]
_IPAC_LABELS = {"lang", "US", "UK", "local", "pron", "audio", "icon", "endash", ""}
_FAMILY_FIRST = {"ja", "zh", "ko", "vi", "hu"}   # the guide's name order is reversed


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", "".join(c for c in s if c in _VOCAB)).strip()


def from_ipac_en(template: str) -> str:
    """'IPAc-en|b|i|ˈ|ɒ|n|s|eɪ|audio=...' → 'biˈɑnsA'."""
    parts = [p.strip() for p in template.split("|")[1:]]
    s = "".join(" " if p == "_" else p for p in parts if "=" not in p and p not in _IPAC_LABELS)
    s = s.replace(".", "")
    for a, b in _EN:
        s = s.replace(a, b)
    return _clean(s)


def from_native(ipa: str) -> str:
    """Native IPA → Kokoro phonemes. Japanese pitch drop (ꜜ) becomes stress."""
    s = ipa.replace(".", "").replace("‿", " ")
    s = re.sub(r"([^aeiouɯ\sꜜ]*[aeiouɯː]+)ꜜ", r"ˈ\1", s)
    for a, b in _NATIVE:
        s = s.replace(a, b)
    return _clean(s)


_IPAC_RE = re.compile(r"\{\{\s*IPAc-en\s*\|([^}]*)\}\}")
_IPA_RE = re.compile(r"\{\{\s*IPA(?:-([a-z-]+))?\s*\|(?:([a-z]{2,3}(?:-[A-Za-z0-9]+)?)\|)?([^|}]+)")


def from_wikitext(name: str, wikitext: str) -> str | None:
    """Phonemes for `name` from an article lead, or None. Only a guide with
    one word per word of the name is used (leads often spell out a full birth
    name instead)."""
    start = wikitext.find("'''")
    lead = wikitext[start:start + 3000] if start >= 0 else wikitext[:3000]
    words = len(name.split())
    native = None
    for m in _IPA_RE.finditer(lead):
        lang = m.group(1) or m.group(2) or ""
        if lang.startswith("en") or not lang:
            continue
        ph = from_native(m.group(3))
        parts = ph.split()
        if len(parts) == words:
            if lang.split("-")[0] in _FAMILY_FIRST:
                parts.reverse()
            native = (lang, " ".join(parts))
            break
    if native and native[0].startswith("es"):
        return native[1]                      # Spanish names in Spanish, always
    for m in _IPAC_RE.finditer(lead):
        ph = from_ipac_en("IPAc-en|" + m.group(1))
        if len(ph.split()) == words:
            return ph
    return native[1] if native else None


class Pronouncer:
    """The learned lexicon, plus a background worker that grows it."""

    def __init__(self, path: Path | None = None, fetch=None):
        self.path = Path(path or settings.DATA_DIR / "pronunciations.json")
        self._fetch = fetch or self._wikipedia
        self._lock = threading.Lock()
        self._queue: deque = deque()
        self._wake = threading.Event()
        self._thread = None
        self._day = (time.strftime("%Y-%m-%d"), 0)
        self._session = requests.Session()
        self._session.headers["User-Agent"] = _UA
        self._mtime = 0.0
        self._data = self._load()
        self._rx = None

    # ── Store ────────────────────────────────────────────────────────────

    def _load(self) -> dict:
        try:
            self._mtime = self.path.stat().st_mtime
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        data.setdefault("say", {})
        data.setdefault("miss", {})
        return data

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1, sort_keys=True))
        tmp.replace(self.path)
        self._mtime = self.path.stat().st_mtime

    def _fresh(self):
        """Pick up hand edits to the file (call with the lock held)."""
        try:
            if self.path.stat().st_mtime != self._mtime:
                self._data = self._load()
                self._rx = None
        except OSError:
            pass

    def learn(self, name: str, phonemes: str, source: str = "manual"):
        with self._lock:
            self._fresh()
            self._data["say"][name] = {"ph": phonemes, "src": source, "t": int(time.time())}
            self._data["miss"].pop(name, None)
            self._rx = None
            self._save()
        log.info("Pronounce: learned %s → /%s/ (%s)", name, phonemes, source)

    def say_for(self, text: str) -> dict:
        """{name: phonemes} for the learned names in `text`."""
        with self._lock:
            self._fresh()
            say = self._data["say"]
            if not say:
                return {}
            if self._rx is None:
                keys = sorted(say, key=len, reverse=True)
                self._rx = re.compile("|".join(rf"(?<![\w-]){re.escape(k)}(?![\w-])" for k in keys))
            return {m.group(0): say[m.group(0)]["ph"] for m in self._rx.finditer(text)}

    # ── Learning ─────────────────────────────────────────────────────────

    def notice(self, names: list[str]) -> None:
        """Queue names the TTS had to guess; looked up later, one at a time."""
        now = time.time()
        with self._lock:
            for name in names:
                name = name.strip()
                if (not name or len(name) > 60 or name in self._data["say"]
                        or now - self._data["miss"].get(name, 0) < _MISS_RETRY_S
                        or name in self._queue or len(self._queue) >= _QUEUE_MAX):
                    continue
                self._queue.append(name)
            if self._queue and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, name="pronounce", daemon=True)
                self._thread.start()
        self._wake.set()

    def _run(self):
        while True:
            with self._lock:
                if not self._queue:
                    return
                name = self._queue.popleft()
            today = time.strftime("%Y-%m-%d")
            if self._day[0] != today:
                self._day = (today, 0)
            if self._day[1] >= _DAILY_CAP:
                log.info("Pronounce: daily lookup cap reached; %s waits", name)
                with self._lock:
                    self._queue.clear()
                return
            self._day = (today, self._day[1] + 1)
            self.lookup(name)
            time.sleep(_GAP_S)

    def lookup(self, name: str) -> str | None:
        try:
            wikitext = self._fetch(name)
        except Exception as exc:   # network trouble: try again another day
            log.info("Pronounce: lookup failed for %s: %s", name, exc)
            return None
        ph = from_wikitext(name, wikitext) if wikitext else None
        if ph:
            self.learn(name, ph, "wikipedia")
            return ph
        with self._lock:
            self._fresh()
            self._data["miss"][name] = int(time.time())
            self._save()
        log.info("Pronounce: no guide for %s", name)
        return None

    def _wikipedia(self, name: str) -> str:
        """The article's lead wikitext, or "" (missing, or a disambiguation page)."""
        r = self._session.get(_API, timeout=8, params={
            "action": "parse", "page": name, "prop": "wikitext|properties", "section": 0,
            "redirects": 1, "format": "json", "formatversion": 2})
        if r.status_code == 429:
            raise RuntimeError("rate limited")
        r.raise_for_status()
        parse = r.json().get("parse") or {}
        if "disambiguation" in (parse.get("properties") or {}):
            return ""
        return parse.get("wikitext") or ""


_instance = None
_instance_lock = threading.Lock()


def get() -> Pronouncer:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = Pronouncer()
        return _instance
