#!/usr/bin/env python3
"""privacy.py and worldview.py (2026-12-08): what Antigua says about her data
comes from the settings that enforce it, and her stances come with dated facts.

Run: python3 tests/test_privacy_worldview.py   (also works under pytest)
"""

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import persona, privacy, settings, worldview

EXAMPLE = Path(__file__).parent.parent / "server" / "config" / "stances.example.yaml"
LOCAL = worldview.STANCES_FILE.exists()


@pytest.fixture
def example_stances():
    """The tracked template's stances, whatever this checkout has locally."""
    worldview.load(EXAMPLE)
    yield
    worldview.load()


def test_facts_follow_the_settings():
    """Retention numbers are read from the files and settings that enforce them."""
    assert privacy.log_days() == 7 and privacy.capture_days() == 7 and privacy.follow_up_seconds() == 8
    keep = privacy.answer("How long do you keep what I say?")
    assert f"remember for {settings.MEMORY_TTL_DAYS} days" in keep and "7 days" in keep
    old = settings.MEMORY_TTL_DAYS
    try:
        settings.MEMORY_TTL_DAYS = 30
        assert "remember for 30 days" in privacy.answer("How long do you keep what I say?")
    finally:
        settings.MEMORY_TTL_DAYS = old


def test_honest_about_what_leaves():
    """The mic is always on, searches are made from the question, Shazam gets a fingerprint."""
    listen = privacy.answer("Are you always listening?")
    assert "always on" in listen and "Shazam" in listen
    leave = privacy.answer("Where does my data go?")
    assert "made from your question" in leave and "Google" in leave
    assert "not your question" not in leave.lower()
    train = privacy.answer("What were you trained on?", model="Qwen 3.5", maker="Alibaba's Qwen team")
    assert "Alibaba" in train and "without asking" in train


def test_routing():
    """Privacy, worldview and everyday lines go where they belong."""
    for q in ("Are you always listening?", "Where does my data go?", "How was your voice made?",
              "Was the AI you run on trained ethically?", "Can you delete what I said?"):
        assert persona.read_turn(q) == "privacy", q
    for q in ("Train my voice", "Delete my timer", "Play the data song", "Is the ice cream good?"):
        assert persona.read_turn(q) not in ("privacy", "worldview"), q
    for q in ("¿Siempre me estás escuchando?", "¿A dónde van mis datos?", "¿Con qué te entrenaron?",
              "¿Está bien clonar una voz?"):
        assert persona.read_turn(q) == "privacy", q
    es = privacy.answer("¿A dónde van mis datos?", lang="es")
    assert "hecha con tu pregunta" in es and "Shazam" in es
    assert privacy.answer("¿Está bien clonar una voz?", lang="es") is None
    # Right and wrong goes to the model with her view; facts don't.
    assert privacy.answer("Is it ethical to clone a voice?") is None


def _check_routing():
    """Every topic's asks reach it; its not_asks (the news, plain questions) don't."""
    data = yaml.safe_load(worldview.local_or_example(worldview.STANCES_FILE).read_text())
    for name, t in data["topics"].items():
        for q in t.get("asks") or ():
            assert worldview.topic(q) == name and persona.read_turn(q) == "worldview", q
        for q in t.get("not_asks") or ():
            assert persona.read_turn(q) != "worldview", q
        assert "any mention of being given facts" in worldview.hint(name)


@pytest.mark.usefixtures("example_stances")
def test_stances_come_from_the_file(monkeypatch):
    """The template's topics route by its asks; the AI view joins only questions of right and wrong."""
    monkeypatch.setattr(worldview, "STANCES_FILE", EXAMPLE)
    _check_routing()
    assert worldview.AI_VIEW in privacy.hint("Is it ethical to clone a voice?")
    assert worldview.AI_VIEW not in privacy.hint("Are you always listening?")


def test_no_stances_file(tmp_path):
    """Without a stances file she has no topic stances, and nothing breaks."""
    try:
        worldview.load(tmp_path / "stances.yaml")
        assert worldview.TOPICS == {} and worldview.AI_VIEW == ""
        assert worldview.topic("What do you think about climate change?") is None
        assert privacy.hint("Is it ethical to clone a voice?").endswith("Give your honest view.")
    finally:
        worldview.load()


@pytest.mark.skipif(not LOCAL, reason="household stances are local only")
def test_local_stances():
    """This house's stances (config/stances.yaml) route by their own asks."""
    _check_routing()


if __name__ == "__main__":
    test_facts_follow_the_settings()
    test_honest_about_what_leaves()
    test_routing()
    print("PASS")
