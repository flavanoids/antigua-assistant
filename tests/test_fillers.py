#!/usr/bin/env python3
"""Openers placed by code (voice packs Phase 3): at most one, never two
replies in a row, only where they read naturally.

Run: python3 tests/test_fillers.py
"""

import random
import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

import pytest

from antigua_core import fillers, voices


@pytest.fixture(autouse=True)
def _fresh():
    fillers._last.clear()


@pytest.mark.parametrize("reply,want", [
    ("Well, yeah, so, it's about timing.", "Well, it's about timing."),   # a stack keeps its first
    ("Hm… well, maybe.", "Hm… maybe."),
    ("So many people forget that.", "So many people forget that."),     # a real word, not an opener
    ("Well done, honestly.", "Well done, honestly."),
    ("Yeah, no, that's fair.", "Yeah, no, that's fair."),
    ("Yes.", "Yes."),
])
def test_what_the_model_wrote_is_trimmed_to_one(reply, want):
    assert fillers.shape(reply, "c") == want


def test_never_two_in_a_row():
    rng = random.Random(0)
    a = fillers.shape("It's fine.", "c", rate=1.0, rng=rng)
    b = fillers.shape("Well, sure it is.", "c", rate=1.0, rng=rng)
    c = fillers.shape("It's fine.", "c", rate=1.0, rng=rng)
    assert fillers.lead(a) and not fillers.lead(b) and b == "Sure it is." and fillers.lead(c)
    assert fillers.lead(fillers.shape("It's fine.", "other", rate=1.0, rng=rng)), "per conversation"


def test_added_only_where_it_reads_naturally():
    rng = random.Random(3)
    for _ in range(20):
        fillers._last.clear()
        assert fillers.shape("Paris is lovely in spring.", "c", rate=1.0, rng=rng) == "Paris is lovely in spring."
        out = fillers.shape("It's been quiet.", "c", rate=1.0, rng=rng, choices=["Well,", "Yeah,"],
                            heard="what's going on")
        assert out == "Well, it's been quiet.", out          # "What's…?" "Yeah, …" doesn't fit
        fillers._last.clear()
        out = fillers.shape("I think so.", "c", rate=1.0, rng=rng, choices=["Uh,"])
        assert out == "Uh, I think so."                       # "I" keeps its capital
    assert fillers.shape("It's fine.", "z", rate=0.0) == "It's fine."
    assert fillers.shape("Eso depende.", "e", lang="es", rate=1.0, rng=rng, choices=["Pues,"]) == "Pues, eso depende."


def test_pack_settings_are_checked(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    base = "name: P\nconsent: {by: someone, date: 2026-12-05}\n"
    (d / "voice.yaml").write_text(base + "style: {filler_rate: 0.3, fillers: ['Well,']}\n"
                                  "tone: {alert: {expressive.expressive: 2}}\n")
    pack = voices.load_pack(d)
    assert pack.style["filler_rate"] == 0.3 and pack.tone == {"alert": {"expressive.expressive": 2.0}}
    for bad in ("style: {filler_rate: 2}\n", "style: {fillers: Well}\n", "tone: {shout: {a: 1}}\n",
                "tone: {alert: {a: loud}}\n"):
        (d / "voice.yaml").write_text(base + bad)
        with pytest.raises(voices.PackError):
            voices.load_pack(d)


def test_tone_per_language(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    base = "name: P\nconsent: {by: someone, date: 2026-12-05}\n"
    (d / "voice.yaml").write_text(base + "tone: {chat: {en: {mood.valence: 1, pitch.pitch: -0.5}, es: {mood.valence: 0.5}}}\n")
    pack = voices.load_pack(d)
    assert pack.tone == {"chat": {"en": {"mood.valence": 1.0, "pitch.pitch": -0.5}, "es": {"mood.valence": 0.5}}}
    assert voices.tone_controls(pack.tone["chat"], "es") == {"mood.valence": 0.5}
    assert voices.tone_controls({"a": 1.0}, "es") == {"a": 1.0}
    for bad in ("tone: {chat: {fr: {a: 1}}}\n", "tone: {chat: {en: {a: x}}}\n"):
        (d / "voice.yaml").write_text(base + bad)
        with pytest.raises(voices.PackError):
            voices.load_pack(d)

def test_tone_only_when_the_pack_tunes_it(monkeypatch, tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    (d / "voice.yaml").write_text("name: P\nconsent: {by: s, date: 2026-12-05}\ntone: {alert: {x: 1}}\n")
    monkeypatch.setattr(voices, "VOICES_DIR", tmp_path)
    voices.reload()
    try:
        assert voices.tone_for("p", "alert") == "alert"
        assert voices.tone_for("p", "chat") is None and voices.tone_for("nobody", "alert") is None
    finally:
        voices.reload()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "--noconftest", "-p", "no:cacheprovider"]))


def test_opener_not_repeated_in_reply():
    import random
    from antigua_core import fillers
    reply = "I'm doing great, and honestly I'm excited about dinner."
    for seed in range(20):
        out = fillers._add(reply, "en", ["Honestly,", "Okay so,"], "how are you", random.Random(seed))
        assert not out.lower().startswith("honestly")
    assert fillers._add(reply, "en", ["Honestly,"], "how are you", random.Random(1)) == reply
