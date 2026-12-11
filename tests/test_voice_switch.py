#!/usr/bin/env python3
"""Voice switching (voice packs Phase 2): the parser, the handler, the saved
house-wide choice, and alerts staying in the house voice.

Run: python3 tests/test_voice_switch.py
"""

import importlib
import json
import re
import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

import pytest
from antigua_core import pipeline, turn, voices
from antigua_core.intents.voice_switch import parse

voices_skill = importlib.import_module("antigua_core.skills.voices")
caps = importlib.import_module("antigua_core.capabilities")

SERVER = Path(__file__).parent.parent / "server"


def _pack(root, pid, name, *, default=False, lines=""):
    d = root / pid
    d.mkdir()
    (d / "voice.yaml").write_text(f"name: {name}\naliases: [{pid}y]\ndefault: {str(default).lower()}\n"
                                  "consent: {by: someone, date: 2026-12-05}\n")
    if lines:
        (d / "lines.yaml").write_text(lines)


@pytest.fixture
def house(monkeypatch, tmp_path):
    """Two packs: the default 'ana' and 'bea' (with its own greeting), and a state file."""
    _pack(tmp_path, "ana", "Ana", default=True)
    _pack(tmp_path, "bea", "Béa", lines="switch_in:\n  - \"Hey, it's {name}'s voice now.\"\n")
    monkeypatch.setattr(voices, "VOICES_DIR", tmp_path)
    voices.reload()
    state = Path(tempfile.mkdtemp()) / "voice_state.json"
    voices.use_state_file(state)
    said = []
    monkeypatch.setattr(turn, "speak",
                        lambda t, reply, **kw: said.append((reply, voices.active().id)) or reply)
    yield state, said
    voices.use_state_file(Path(tempfile.mkdtemp()) / "none.json")
    voices.reload()


def _say(text):
    return voices_skill.handle_switch(turn.Turn(text, "c1", 0))


@pytest.mark.parametrize("text,want", [
    ("switch to Ana's voice", ("switch", "Ana")),
    ("change your voice to Carla's voice", ("switch", "Carla")),
    ("let me talk to Ana", ("ask", "Ana")),
    ("cambia a la voz de Ana", ("switch", "Ana")),
    ("quiero hablar con Ana", ("ask", "Ana")),
    ("go back to your normal voice", ("back", None)),
    ("vuelve a tu voz normal", ("back", None)),
    ("go back to normal", ("back_bare", None)),
    ("what voices do you have", ("list", None)),
    ("qué voces tienes", ("list", None)),
    ("whose voice is this", ("who", None)),
    ("go back", None),               # the recipe / the screen keep these
    ("switch back to the dashboard", None),
    ("train my voice", None),
    ("who am I", None),
])
def test_parse(text, want):
    assert parse(text) == want


def test_switch_is_house_wide_and_saved(house):
    state, said = house
    assert voices.active().id == "ana"
    assert _say("switch to Bea's voice") == "Hey, it's Béa's voice now."
    assert said[-1][1] == "bea", "the greeting is spoken in the new voice"
    assert json.loads(state.read_text())["active"] == "bea"
    voices.use_state_file(state)                  # a restart keeps it
    assert voices.active().id == "bea"
    assert _say("let me talk to beay") == "You're already hearing Béa's voice."   # alias
    assert _say("go back to normal") == "Back to my usual voice."
    assert said[-1][1] == "ana" and json.loads(state.read_text())["active"] is None


def test_bare_names_and_back_only_when_they_fit(house):
    assert _say("put the music on") is None
    assert _say("switch to netflix") is None
    assert _say("go back to normal") is None, "nothing switched in: someone else's 'normal'"
    assert _say("go back to your normal voice") == "This is my usual voice already."
    assert _say("switch to Carla's voice") == "I don't have Carla's voice. I have Ana's and Béa's."


def test_list_and_who(house):
    assert _say("what voices do you have") == "I've got Ana's and Béa's voices. Right now it's Ana's."
    _say("cambia a la voz de Bea")
    assert _say("whose voice is this") == "I'm borrowing Béa's voice. I'm still Antigua, though."


def test_a_pack_that_disappears_falls_back(house, tmp_path):
    _say("switch to Bea's voice")
    import shutil
    shutil.rmtree(tmp_path / "bea")
    voices.reload()
    assert voices.active().id == "ana"


def test_switch_runs_before_voice_training():
    order = [caps.pre_key(f) for f in pipeline.BEFORE_ROUTING]
    assert order.index("voices.handle_switch") < order.index("voice_training.handle")


def test_alerts_ask_for_the_house_voice():
    """Every unprompted synthesize names the house voice; replies don't (see test_unprompted.py)."""
    for name, alerts in (("antigua_server.py", ("_on_arrive", "_severe_alert_watch")),
                         ("antigua_core/unprompted.py", ("speak", "timer_fired"))):
        src = (SERVER / name).read_text()
        for fn in alerts:
            indent = re.search(rf"^( *)def {fn}\(", src, re.MULTILINE).group(1)  # method or not
            body = re.search(rf"^{indent}def {fn}\(.*?(?=^{indent}def |\Z)", src,
                             re.DOTALL | re.MULTILINE).group(0)
            calls = re.findall(r"synthesize\((.*)", body)
            assert calls and all("voice=voices.default().id" in c for c in calls), (name, fn, calls)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "--noconftest", "-p", "no:cacheprovider"]))
