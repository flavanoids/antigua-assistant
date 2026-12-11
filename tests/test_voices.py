#!/usr/bin/env python3
"""Tests for antigua_core.voices: voice packs (voice + personality per folder).

Run: python3 tests/test_voices.py
"""

import os
import random
import shutil
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import chat, household_memory, persona, settings, voices

TEMPLATE = Path(__file__).parent.parent / "voices" / "_template"


def _pack(root: Path, pid: str, *, default=False, consent=True, style="", persona_md="", lines="",
          sound="") -> Path:
    d = root / pid
    d.mkdir(parents=True)
    meta = f"name: {pid.title()}\ndefault: {str(default).lower()}\n"
    if consent:
        meta += "consent: {by: someone, date: 2026-12-05}\n"
    (d / "voice.yaml").write_text(meta + style + sound)
    if persona_md:
        (d / "persona.md").write_text(persona_md)
    if lines:
        (d / "lines.yaml").write_text(lines)
    return d


def _use(root: Path):
    voices.VOICES_DIR = root
    voices.reload()


def run():
    settings.configure({})
    household_memory.store = lambda: types.SimpleNamespace(pref=lambda k, d: d)
    root = Path(tempfile.mkdtemp())

    # No packs: the built-in voice, and the code's own defaults.
    _use(root)
    assert voices.active() is voices.BUILTIN
    assert chat.hint() == chat.HINT and chat.opener() in chat._OPENERS
    assert voices.render_prompt("A\n{{persona:character}}\nB", voices.active()) == "A\nB", "empty slot drops its line"
    assert voices.render_prompt("no slots here\n", voices.active()) == "no slots here\n"

    # The template in the repo parses, and is skipped where packs live (leading _).
    t = voices.load_pack(TEMPLATE)
    assert t.name == "Example" and not t.sound, t          # its embedding doesn't exist: default sound
    assert set(t.persona) == {"character", "voice_remark", "defense", "rough_day", "speaking", "humor", "language", "spanish"}
    shutil.copytree(TEMPLATE, root / "_template")
    assert voices.load_all(root) == {}

    # A broken pack is skipped, never taking the rest down.
    _pack(root, "noconsent", consent=False)
    _pack(root, "badstyle", style="style: {sparkle: 9}\n")
    _pack(root, "badedge", style="style: {edge: [a, b]}\n")
    _pack(root, "badkokoro", style="kokoro: {en: {af_heart: 0}}\n")
    _pack(root, "badlang", style="kokoro: {fr: {af_heart: 1}}\n")
    assert voices.load_all(root) == {}
    for p in ("noconsent", "badstyle", "badedge", "badkokoro", "badlang"):
        shutil.rmtree(root / p)
    try:
        voices.load_pack(_pack(root, "x", consent=False))
        raise AssertionError("a pack without consent must not load")
    except voices.PackError as exc:
        assert "consent" in str(exc)
    shutil.rmtree(root / "x")

    # The house voice fills the prompt and sets the style.
    emb = root / "a.npy"
    emb.write_bytes(b"\0" * 8)
    _pack(root, "house", default=True,
          persona_md="# title\n<!-- note -->\n## character\nYou are house.\n\n## humor\nDry.\n",
          style="style:\n  joke_styles: [Only puns]\n  chat_hint: HOUSE HINT\n  sass: 0\n"
                "  edge: [e0, e1, e2, e3]\n  voice_remark_hint: HOUSE VOICE\n",
          lines="openers: [Hi from house]\ngoodbyes: [Bye from house]\n",
          sound=f"sound:\n  en: {{embedding: {emb}, controls: {{expressive.expressive: 3}}, tilt_db: -14}}\n"
                f"  es: {{embedding: missing.npy}}\n")
    _pack(root, "guest", persona_md="## character\nYou are guest.\n",
          style="kokoro:\n  en: {af_heart: 1, ef_dora: 0.5}\n")
    _use(root)
    house = voices.active()
    assert house.id == "house" and set(voices.packs()) == {"house", "guest"}
    assert house.sound["en"].embedding == str(emb) and house.sound["en"].tilt_db == -14.0
    assert "es" not in house.sound, "a missing embedding leaves that language on the default sound"
    assert voices.packs()["guest"].kokoro == {"en": {"af_heart": 1.0, "ef_dora": 0.5}} and house.kokoro == {}
    tmpl = "Top\n{{persona:character}}\nMid\n  {{persona:humor}}\n{{persona:language}}\nEnd"
    assert voices.render_prompt(tmpl, house) == "Top\nYou are house.\nMid\nDry.\nEnd"
    # Another voice overrides only what it has; the rest is the house voice's.
    assert voices.render_prompt(tmpl, voices.packs()["guest"]) == "Top\nYou are guest.\nMid\nDry.\nEnd"

    assert chat.hint() == "HOUSE HINT"
    assert chat.opener() == "Hi from house" and chat.goodbye() == "Bye from house"
    d = persona.direct("tell me a joke", "c1", now=datetime(2026, 12, 5, 14), rng=random.Random(1))
    assert "Only puns." in d.hint, d.hint
    d = persona.direct("how are you", "c2", now=datetime(2026, 12, 5, 14), rng=random.Random(1))
    assert d.hint.endswith("e0"), d.hint                     # sass 0 from the pack
    d = persona.direct("you sound just like him", "c3", now=datetime(2026, 12, 5, 14))
    assert d.hint.startswith("HOUSE VOICE"), d.hint

    # The household's own "less sass" still beats the voice.
    household_memory.store = lambda: types.SimpleNamespace(pref=lambda k, dflt: 2 if k == "sass" else dflt)
    d = persona.direct("how are you", "c4", now=datetime(2026, 12, 5, 14))
    assert d.hint.endswith("e2"), d.hint

    shutil.rmtree(root, ignore_errors=True)
    print("test_voices: all passed")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    run()
