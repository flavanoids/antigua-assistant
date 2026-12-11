#!/usr/bin/env python3
"""Tests for antigua_core.persona — the per-turn stage direction.

Run: python3 tests/test_persona.py
"""

import random
import sys
from datetime import datetime
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import persona
from antigua_core import settings


def run():
    settings.configure({})
    read = persona.read_turn
    # Reading the moment.
    for s, kind in [
        ("tell me a joke", "joke"), ("know any good jokes?", "joke"),
        ("tell me a joke about cats", "joke"), ("make me laugh", "joke"),
        ("roast me", "roast"), ("you're so useless", "jab"), ("shut up", "jab"),
        ("fuck you", "jab"), ("fuck off", "jab"), ("you're full of shit", "jab"),
        ("bite me", "jab"), ("bullshit", "jab"),
        ("what the fuck", "chat"), ("damn it", "chat"), ("holy shit", "chat"),
        ("don't you think that's kind of fucked up?", "chat"),
        ("thank you", "praise"), ("you're hilarious", "praise"),
        ("how are you", "about_her"), ("what's your favorite song", "about_her"),
        ("are you real", "about_her"), ("I'm so tired", "chat"), ("guess what", "chat"),
        ("are you an AI", "about_her"), ("are you a chatbot", "about_her"),
        ("how do you work", "about_her"),
        ("good morning", "chat"),
        # A remark on the voice she borrows; a comparison to a thing isn't a compliment.
        ("wow, you sound just like him", "voice"), ("is that really your voice", "voice"),
        ("you sound like a broken record", None),
        # Facts and tasks stay plain.
        ("what's the capital of France", None), ("how many cups in a gallon", None),
        ("who won the world series", None), ("turn off the lights", None),
    ]:
        assert read(s) == kind, (s, read(s), kind)
    # Follow-ups only count right after a joke.
    assert read("another one", "joke") == "encore"
    assert read("another one", None) is None
    assert read("that wasn't funny", "joke") == "heckle"
    assert read("I don't get it", "encore") == "heckle"

    # Joke directions: a subject and a device, both rotate rather than repeat.
    rng = random.Random(7)
    now = datetime(2026, 10, 5, 19, 0)  # a Monday evening in October
    seen_devices, seen_subjects, seen_styles = [], [], []
    for i in range(4):
        d = persona.direct("tell me a joke", f"c{i}", now=now, rng=rng)
        assert d.kind == "joke" and d.temperature > 0.7 and ", about " in d.hint
        seen_subjects.append(d.hint.split(", about ")[1].split(";")[0])
        seen_devices.append(d.hint.split("to build it, ")[1].split(". ")[0])
        seen_styles.append(d.hint.split("don't explain it. ")[1].split(". ")[0])
        persona.record(d, f"Joke number {i} goes like this and lands.")
    assert len(set(seen_devices)) == 4, seen_devices
    # The delivery rotates too (user decision 2026-12-05): deadpan, pun, absurd, dark.
    assert set(seen_styles) == set(persona.STYLES), seen_styles
    again = persona.direct("tell me a joke", "c4", now=now, rng=rng)
    assert again.hint.split("don't explain it. ")[1].split(". ")[0] != seen_styles[-1]
    assert len(set(seen_subjects)) == 4, seen_subjects
    # A first turn never gets a callback (nothing to call back to).
    assert "earlier in this conversation" not in " ".join(seen_devices)
    # Told jokes are named so the next one isn't the same.
    d = persona.direct("tell me a joke", "c9", now=now, rng=rng)
    assert '"Joke number 3 goes like this and…"' in d.hint, d.hint
    # An asked-for subject wins.
    d = persona.direct("tell me a joke about tacos", "c10", now=now, rng=rng)
    assert ", about tacos;" in d.hint

    # Conversation memory: "another one" after a joke in the same conversation.
    persona.direct("tell me a joke", "conv", now=now, rng=rng)
    d = persona.direct("one more", "conv", now=now, rng=rng)
    assert d.kind == "encore" and "different joke from the last" in d.hint

    # Edge: late night is gentler; a jab gets more.
    settings.PERSONA_SASS = 2
    late = persona.direct("how are you", "x1", now=datetime(2026, 10, 5, 2, 0))
    day = persona.direct("how are you", "x2", now=datetime(2026, 10, 5, 14, 0))
    jab = persona.direct("you're dumb", "x3", now=datetime(2026, 10, 5, 14, 0))
    assert late.hint.endswith(persona._EDGE[1]) and day.hint.endswith(persona._EDGE[2])
    assert jab.hint.endswith(persona._EDGE[3])
    settings.PERSONA_SASS = 0
    assert persona.direct("you're dumb", "x4", now=datetime(2026, 10, 5, 14, 0)).hint.endswith(persona._EDGE[1])

    # Plain questions get nothing.
    assert persona.direct("what time does the store close", "y") is None
    # Only a question about how she works carries the model (sysinfo.model_phrase);
    # "are you an AI" gets no specs, and a fresh-wording note once she's answered one.
    assert "you're an AI running on" in persona.direct("how do you work", "z").hint
    ai = persona.direct("are you an AI", "z3")
    assert "AI running on" not in ai.hint and "No model names" in ai.hint and ai.subject == "identity"
    persona.record(ai, "Yep, an AI, and the best thing in this kitchen.")
    assert "Yep, an AI, and the best" in persona.direct("are you real", "z4").hint
    assert "AI running on" not in persona.direct("why are you called Antigua", "z2").hint
    # A request to play along gets its own direction; a habit of theirs doesn't.
    assert persona.direct("can you roleplay as a pirate captain", "p").kind == "play"
    assert persona.read_turn("I pretend to like jazz") is None
    # A remark on her borrowed voice gets the joke direction.
    assert "picked it up from them" in persona.direct("wow, you sound just like him", "v").hint
    # A hard time gets warmth, never the sass level (grounded chat Phase 3).
    for said in ("I had a really rough day.", "Tuve un día bien pesado.", "I'm so stressed.", "Estoy triste."):
        d = persona.direct(said, "r")
        assert d.kind == "rough" and "No jokes" in d.hint and not d.hint.endswith(tuple(persona._EDGE)), said
    for said in ("I'm down to help.", "How was your day?", "Tell me about rough seas."):
        assert persona.read_turn(said) != "rough", said
    print("persona: all passed")

def test_roast_me_uses_house_details_and_stays_short():
    settings.configure({})
    import json as _j
    (settings.DATA_DIR / "recipe_box.json").write_text(_j.dumps(
        {"history": [{"dish": "grilled cheese", "cooked": False}]}))
    d = persona.direct("roast me", "r1", rng=random.Random(3))
    assert d.kind == "roast" and d.subject == "me" and d.max_tokens and d.max_tokens <= 80
    lines = {persona.roast_line(random.Random(i)) for i in range(40)}
    assert any("grilled cheese" in x for x in lines), lines
    assert all("{" not in x for x in lines)
    other = persona.direct("roast my brother", "r2", rng=random.Random(3))
    assert other.kind == "roast" and other.subject is None and "grilled cheese" not in other.hint


if __name__ == "__main__":
    run()
    test_roast_me_uses_house_details_and_stays_short()
