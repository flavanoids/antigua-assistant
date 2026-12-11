"""Voice packs: one folder per voice, holding how it sounds and who it is.

Each pack is a folder under ANTIGUA_VOICES_DIR (default /etc/antigua/voices),
never in git (voice data stays off it). The repo carries only the template,
voices/_template/. A pack folder holds:

  voice.yaml   name, consent, sound per language, style overrides, topics
  persona.md   personality text, as "## <section>" blocks; the system prompt's
               "{{persona:<section>}}" lines are filled from it
  lines.yaml   optional: openers, goodbyes

Anything a pack leaves out keeps the code's own default (chat.py, persona.py,
the TTS server's constants), so a pack only states how it differs. With no packs
at all, nothing changes and everything runs on those defaults (the backup box, CI).

Plan and decisions: the voice packs design notes. Phase 0 picks the
pack marked `default: true`; switching voices comes later.

Only the standard library and PyYAML: the TTS server imports this too.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

VOICES_DIR = Path(os.environ.get("ANTIGUA_VOICES_DIR", "/etc/antigua/voices"))
LANGS = ("en", "es")
_SECTION_RE = re.compile(r"^##\s+([a-z0-9_]+)\s*$", re.M)
_SLOT_RE = re.compile(r"^[ \t]*\{\{persona:([a-z0-9_]+)\}\}[ \t]*\n?", re.M)
_STYLE_KEYS = {"chat_hint", "joke_styles", "edge", "voice_remark_hint", "sass",
               "filler_rate", "fillers", "fillers_es"}
TONES = ("chat", "task", "alert")
# Topics a pack can own (topics: in voice.yaml), by the routes that answer them
# (classify.py). A turn on an owned topic is answered in the owner's voice and
# personality, with no hand-off line (user decision 2026-12-05: silent swap).
# Alerts never swap: they ask for the house voice by name.
TOPIC_ROUTES = {
    "cooking": ("recipe", "recipe_question", "substitution"),
    "sports": ("sports",),
    "weather": ("weather", "air"),
    "news": ("news", "podcast"),
    "music": ("music",),
    "movies": ("movies", "shows", "tv"),
    "knowledge": ("knowledge", "knowledge_followup", "search", "research"),
    "chat": ("llm",),
    "home": ("govee", "outlets", "climate"),
    "timers": ("timer_set", "timer_status", "timer_cancel", "timer_add", "timer_pause", "timer_reset",
               "alarm_set", "alarm_change", "alarm_skip", "stopwatch", "reminder_set"),
    "travel": ("commute", "flights"),
    "money": ("market",),
}
_ROUTE_TOPIC = {r: t for t, routes in TOPIC_ROUTES.items() for r in routes}   # reply kinds a pack can tune its sound for (tone:)


class PackError(ValueError):
    pass


@dataclass
class Sound:
    embedding: str                       # absolute path of the speaker embedding (.npy)
    controls: dict = field(default_factory=dict)
    conditions: dict | None = None
    tilt_db: float | None = None


@dataclass
class VoicePack:
    id: str
    name: str
    path: Path | None = None
    aliases: list[str] = field(default_factory=list)
    consent: dict = field(default_factory=dict)
    grammar_gender: str = "f"
    default: bool = False
    sound: dict[str, Sound] = field(default_factory=dict)
    kokoro: dict[str, dict[str, float]] = field(default_factory=dict)   # Kokoro blend per language
    style: dict = field(default_factory=dict)
    topics: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)   # owns every turn in these languages ("es")
    tone: dict[str, dict] = field(default_factory=dict)       # reply kind -> ZONOS control overrides
    person: str = ""          # whose voice it is, as speaker ID names them (default: consent.by)
    persona: dict[str, str] = field(default_factory=dict)
    lines: dict[str, list[str]] = field(default_factory=dict)

    def style_or(self, key: str, default):
        """This pack's style value, or the code's default when it doesn't set one."""
        return self.style.get(key, default)

    def lines_or(self, key: str, default: list[str]) -> list[str]:
        return self.lines.get(key) or default


# The pack used when none is installed: no sound (the TTS server's env and
# constants apply), no persona text, no overrides.
BUILTIN = VoicePack(id="builtin", name="Antigua")


def parse_persona(text: str) -> dict[str, str]:
    """'## section' blocks -> {section: text}. Text before the first heading
    (a title, notes for whoever fills it in) is ignored, and so are HTML comments."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    parts = _SECTION_RE.split(text)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def load_pack(folder: Path) -> VoicePack:
    """One pack from its folder. Raises PackError saying what is wrong."""
    meta_path = folder / "voice.yaml"
    try:
        meta = yaml.safe_load(meta_path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise PackError(f"{meta_path}: {exc}") from exc
    if not isinstance(meta, dict):
        raise PackError(f"{meta_path}: not a mapping")
    pid = str(meta.get("id") or folder.name)
    if not meta.get("name"):
        raise PackError(f"{meta_path}: needs a name")
    consent = meta.get("consent") or {}
    if not (isinstance(consent, dict) and consent.get("by") and consent.get("date")):
        raise PackError(f"{meta_path}: needs consent: {{by: <who agreed>, date: <when>}}")
    if meta.get("grammar_gender", "f") not in ("f", "m"):
        raise PackError(f"{meta_path}: grammar_gender is f or m")
    sound = {}
    for lang, s in (meta.get("sound") or {}).items():
        if lang not in LANGS:
            raise PackError(f"{meta_path}: sound.{lang}: languages are {', '.join(LANGS)}")
        if not isinstance(s, dict) or not s.get("embedding"):
            raise PackError(f"{meta_path}: sound.{lang} needs an embedding")
        emb = (folder / str(s["embedding"])).resolve()
        if not emb.is_file():
            # The backup box gets packs without their embeddings (it speaks Kokoro):
            # the personality still applies, only this sound is left out.
            print(f"voices: {pid}: sound.{lang}: no file {emb}; using the default sound", file=sys.stderr)
            continue
        sound[lang] = Sound(str(emb), dict(s.get("controls") or {}), s.get("conditions"),
                            None if s.get("tilt_db") is None else float(s["tilt_db"]))
    kokoro = meta.get("kokoro") or {}
    if not isinstance(kokoro, dict) or any(
            lang not in LANGS or not isinstance(b, dict) or not b
            or not all(isinstance(w, (int, float)) and w > 0 for w in b.values()) for lang, b in kokoro.items()):
        raise PackError(f"{meta_path}: kokoro is {{en: {{<kokoro voice>: <weight>, ...}}, es: ...}}")
    style = dict(meta.get("style") or {})
    unknown = set(style) - _STYLE_KEYS
    if unknown:
        raise PackError(f"{meta_path}: unknown style keys {sorted(unknown)}; known: {sorted(_STYLE_KEYS)}")
    if "edge" in style and (not isinstance(style["edge"], list) or len(style["edge"]) != 4):
        raise PackError(f"{meta_path}: style.edge is a list of 4 tones, warm to sharp")
    topics = [str(t) for t in meta.get("topics") or []]
    unknown_topics = set(topics) - set(TOPIC_ROUTES)
    if unknown_topics:
        raise PackError(f"{meta_path}: unknown topics {sorted(unknown_topics)}; known: {sorted(TOPIC_ROUTES)}")
    languages = [str(x) for x in meta.get("languages") or []]
    if set(languages) - {"en", "es"}:
        raise PackError(f"{meta_path}: languages is a list of en/es: the pack answers every turn in them")
    rate = style.get("filler_rate")
    if rate is not None and not (isinstance(rate, (int, float)) and 0 <= rate <= 1):
        raise PackError(f"{meta_path}: style.filler_rate is a share of chat replies, 0 to 1")
    for key in ("fillers", "fillers_es"):
        if key in style and not (isinstance(style[key], list) and all(isinstance(f, str) and f for f in style[key])):
            raise PackError(f"{meta_path}: style.{key} is a list of openers like \"Well,\"")
    tone = meta.get("tone") or {}
    if not isinstance(tone, dict) or any(k not in TONES or not _tone_ok(c) for k, c in tone.items()):
        raise PackError(f"{meta_path}: tone is {{chat|task|alert: {{<zonos control>: <dose>}}}}, "
                        "or per language {chat: {en: {...}, es: {...}}}")
    persona_path = folder / "persona.md"
    persona = parse_persona(persona_path.read_text()) if persona_path.is_file() else {}
    lines_path = folder / "lines.yaml"
    try:
        lines = (yaml.safe_load(lines_path.read_text()) or {}) if lines_path.is_file() else {}
    except yaml.YAMLError as exc:
        raise PackError(f"{lines_path}: {exc}") from exc
    return VoicePack(id=pid, name=str(meta["name"]), path=folder,
                     aliases=[str(a) for a in meta.get("aliases") or []], consent=consent,
                     grammar_gender=meta.get("grammar_gender", "f"), default=bool(meta.get("default")),
                     sound=sound, kokoro={k: {n: float(w) for n, w in b.items()} for k, b in kokoro.items()},
                     style=style, topics=topics, languages=languages,
                     tone={k: _tone_doses(c) for k, c in tone.items() if c},
                     person=str(meta.get("person") or consent["by"]),
                     persona=persona, lines={k: [str(x) for x in v] for k, v in lines.items() if v})


def _tone_ok(c) -> bool:
    """{control: dose}, or per language {en: {control: dose}, es: {...}} (2026-12-09:
    a tone that lifts the pitch needs its own pitch.pitch back-off per language)."""
    if not isinstance(c, dict):
        return False
    if all(isinstance(w, (int, float)) for w in c.values()):
        return True
    return all(lang in ("en", "es") and isinstance(d, dict) and all(isinstance(w, (int, float)) for w in d.values())
               for lang, d in c.items())


def _tone_doses(c: dict) -> dict:
    return {n: ({k: float(w) for k, w in d.items()} if isinstance(d, dict) else float(d)) for n, d in c.items()}


def tone_controls(over: dict, lang: str) -> dict:
    """A pack tone's control overrides for one language."""
    if over and all(isinstance(d, dict) for d in over.values()):
        return dict(over.get(lang) or {})
    return dict(over or {})


def load_all(root: Path | None = None) -> dict[str, VoicePack]:
    """Every pack under root, by id. A broken pack is skipped with a message,
    never taking the others (or Antigua) down. Folders starting with _ or . are skipped."""
    root = root or VOICES_DIR
    packs: dict[str, VoicePack] = {}
    if not root.is_dir():
        return packs
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))):
        if not (folder / "voice.yaml").is_file():
            continue
        try:
            pack = load_pack(folder)
        except PackError as exc:
            print(f"voices: skipping {folder.name}: {exc}", file=sys.stderr)
            continue
        packs[pack.id] = pack
    return packs


_packs: dict[str, VoicePack] | None = None


def packs() -> dict[str, VoicePack]:
    global _packs
    if _packs is None:
        _packs = load_all()
    return _packs


def reload() -> None:
    global _packs
    _packs = None


def default() -> VoicePack:
    """The house voice: the pack marked default (first by id if several), else BUILTIN."""
    marked = [p for p in packs().values() if p.default]
    return marked[0] if marked else BUILTIN


# The house-wide voice, chosen by "switch to <name>'s voice" (user decision
# 2026-12-05: the whole house, until someone switches back). Kept in a small
# JSON file the server names at startup, so a restart keeps it. With no file
# set (the TTS server, tests), the default speaks.
_state_file: Path | None = None
_active_id: str | None = None


def use_state_file(path: Path) -> None:
    global _state_file, _active_id
    _state_file, _active_id = Path(path), None
    try:
        _active_id = json.loads(_state_file.read_text()).get("active") or None
    except (OSError, ValueError, AttributeError):
        pass


_turn = threading.local()   # this turn's topic owner (speak_for_turn), per thread


def house_active() -> VoicePack:
    """The house-wide voice: the one switched to, else the default. A switched-to
    pack that is gone (deleted, broken) falls back to the default."""
    return packs().get(_active_id or "") or default()


def active() -> VoicePack:
    """The voice speaking now: this turn's topic owner, else the house-wide voice."""
    own = getattr(_turn, "id", None)
    return (packs().get(own) if own else None) or house_active()


def speak_for_turn(pack_id: str | None) -> None:
    """Answer this thread's current turn as pack_id (None: back to the house-wide voice)."""
    _turn.id = pack_id


def topic_of(route: str) -> str | None:
    return _ROUTE_TOPIC.get(route)


# Topics whose turns are claimed by food talk (2026-12-09): a chat or knowledge
# question about food belongs to the cooking owner; tasks (timers, music...) don't.
_FOOD_CLAIMS = (None, "chat", "knowledge")


def owner(route: str, lang: str = "en", text: str = "") -> VoicePack | None:
    """The pack that should answer a turn on this route instead of the voice
    speaking now, or None. A pack that owns the turn's language (languages:)
    answers it whatever the route; else the topic's owner, where a chat or
    knowledge turn about food (food_talk) is cooking. The voice speaking now
    keeps a topic it owns too; a pack without a Spanish sound doesn't take
    Spanish turns."""
    now = house_active()
    by_lang = [p for p in packs().values() if lang in p.languages and lang in p.sound]
    if by_lang:
        return None if now in by_lang else min(by_lang, key=lambda p: p.name)
    topic = topic_of(route)
    if topic in _FOOD_CLAIMS and text:
        from .food_talk import is_food
        if is_food(text):
            topic = "cooking"
    if topic is None:
        return None
    owners = [p for p in packs().values() if topic in p.topics]
    if not owners or now in owners:
        return None
    owners = [p for p in owners if lang != "es" or "es" in p.sound]
    return min(owners, key=lambda p: p.name) if owners else None


def set_active(pack_id: str | None) -> VoicePack:
    """Switch the house to pack_id (None or the default's id: back to normal)."""
    global _active_id
    if pack_id is not None and pack_id not in packs():
        raise KeyError(pack_id)
    _active_id = None if pack_id in (None, default().id) else pack_id
    if _state_file is not None:
        tmp = _state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"active": _active_id, "at": int(time.time())}))
        tmp.replace(_state_file)
    return active()


def clones_of(person: str) -> list[VoicePack]:
    """The packs of person's voice (pack.person, as speaker ID names them)."""
    return [p for p in packs().values() if p.person.lower() == person.lower()]


def forget(person: str) -> list[str]:
    """Delete every pack of person's voice: its folder (persona, lines, samples) and
    its embeddings under VOICES_DIR. The consent promise: "remove my voice" removes
    all of it. Returns the pack ids removed."""
    global _active_id
    gone = []
    for pack in clones_of(person):
        for snd in pack.sound.values():
            emb = Path(snd.embedding).resolve()
            if VOICES_DIR.resolve() in emb.parents:
                emb.unlink(missing_ok=True)
        if pack.path is not None and VOICES_DIR.resolve() in pack.path.resolve().parents:
            shutil.rmtree(pack.path, ignore_errors=True)
        gone.append(pack.id)
    if _active_id in gone:
        set_active(None)
    if gone:
        reload()
    return gone


def tone_for(pack_id: str, tone: str | None) -> str | None:
    """tone if that pack tunes its sound for it, else None (its usual sound,
    and its usual cache keys)."""
    pack = packs().get(pack_id)
    return tone if tone and pack is not None and tone in pack.tone else None


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9áéíóúñü ]+", "", name.lower()).strip()


def find(name: str) -> VoicePack | None:
    """The pack whose name or alias is name ("Bea", "bea's", "Béa")."""
    want = _norm(re.sub(r"['’]s$", "", name.strip()))
    plain = want.translate(_ACCENTS)
    for pack in packs().values():
        for n in (pack.name, pack.id, *pack.aliases):
            if _norm(n).translate(_ACCENTS) == plain:
                return pack
    # Speech-to-text spells names its own way ("Evian" for "Evianne"): compare
    # them as said, doubled letters squeezed and a final silent e dropped.
    said = {p.id: {_sounds(n) for n in (p.name, p.id, *p.aliases)} for p in packs().values()}
    hits = [packs()[pid] for pid, forms in said.items() if _sounds(plain) in forms]
    return hits[0] if len(hits) == 1 else None


def _sounds(name: str) -> str:
    s = re.sub(r"(.)\1+", r"\1", _norm(name).translate(_ACCENTS))
    return s[:-1] if len(s) > 3 and s.endswith("e") else s


_ACCENTS = str.maketrans("áéíóúü", "aeiouu")


def render_prompt(template: str, pack: VoicePack) -> str:
    """Fill each "{{persona:<section>}}" line from the pack's persona.md, falling
    back to the default pack's. A slot neither one fills is dropped with its line,
    and the drop is reported, so the model never sees a placeholder."""
    base = default()

    def fill(m: re.Match) -> str:
        key = m.group(1)
        text = pack.persona.get(key) or base.persona.get(key)
        if not text:
            print(f"voices: prompt slot {key!r} empty for {pack.id}; dropped", file=sys.stderr)
            return ""
        return text + ("\n" if m.group(0).endswith("\n") else "")

    return _SLOT_RE.sub(fill, template)
