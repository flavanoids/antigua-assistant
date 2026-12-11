#!/usr/bin/env python3
"""Topic ownership (voice packs Phase 5) and deleting a person's cloned voice.

Run: python3 tests/test_voice_topics.py
"""

import importlib
import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

import pytest
from antigua_core import answer, pipeline, turn, voices

voices_skill = importlib.import_module("antigua_core.skills.voices")



def _pack(root, pid, name, *, default=False, topics=(), es=False, by=None, languages=()):
    d = root / pid
    d.mkdir()
    emb = root / f"{pid}_en.embedding.npy"
    emb.write_bytes(b"x")
    sound = f"sound:\n  en: {{embedding: {emb}}}\n" + (f"  es: {{embedding: {emb}}}\n" if es else "")
    (d / "voice.yaml").write_text(f"name: {name}\ndefault: {str(default).lower()}\n"
                                  f"consent: {{by: {by or pid}, date: 2026-12-05}}\n"
                                  f"topics: [{', '.join(topics)}]\n"
                                  f"languages: [{', '.join(languages)}]\n" + sound)


@pytest.fixture
def house(monkeypatch, tmp_path):
    _pack(tmp_path, "ana", "Ana", default=True)
    _pack(tmp_path, "bea", "Bea", topics=["cooking", "sports"])
    _pack(tmp_path, "cy", "Cy", topics=["sports"], es=True)
    monkeypatch.setattr(voices, "VOICES_DIR", tmp_path)
    voices.reload()
    voices.use_state_file(Path(tempfile.mkdtemp()) / "state.json")
    yield tmp_path
    voices.speak_for_turn(None)
    voices.use_state_file(Path(tempfile.mkdtemp()) / "none.json")
    voices.reload()


def test_the_owner_answers_its_topic(house):
    assert voices.owner("recipe").id == "bea"
    assert voices.owner("sports").id == "bea", "two owners: the first by name"
    assert voices.owner("sports", "es").id == "cy", "Spanish: only an owner with a Spanish sound"
    assert voices.owner("recipe", "es") is None
    assert voices.owner("weather") is None and voices.owner("timer_set") is None
    assert voices.owner("not_a_route") is None


def test_the_voice_speaking_keeps_a_topic_it_owns(house):
    voices.set_active("cy")
    assert voices.owner("sports") is None
    assert voices.owner("recipe").id == "bea"


def test_a_turn_swaps_silently_and_ends_with_the_turn(house, monkeypatch):
    seen = []

    routes = {"how do I make flan": "recipe", "what's the weather": "weather"}

    def fake(transcript, conversation_id, **_kw):
        voices_skill.swap_for_topic(turn.Turn(transcript, conversation_id, 0), routes[transcript])
        seen.append(voices.active().id)
        return {"response": "ok"}
    monkeypatch.setattr(pipeline, "_dispatch_text", fake)
    pipeline.dispatch_text("how do I make flan", "t1", quiet=True)
    pipeline.dispatch_text("what's the weather", "t1", quiet=True)
    assert seen == ["bea", "ana"] and voices.active().id == "ana"
    assert voices.house_active().id == "ana", "a swap never changes the house-wide voice"


def test_food_questions_go_to_the_cooking_owner(house):
    assert voices.owner("llm", text="is avocado good for you").id == "bea"
    assert voices.owner("knowledge", text="where did tacos al pastor come from").id == "bea"
    assert voices.owner("llm", text="what should we have for dinner tonight").id == "bea"
    assert voices.owner("llm", text="tell me a joke") is None
    assert voices.owner("weather", text="will it rain on the barbecue") is None, "a task stays where it is"
    assert voices.owner("timer_set", text="set a pasta timer for ten minutes") is None
    assert voices.owner("llm", text="turn on the apple tv") is None


def test_food_words():
    from antigua_core.food_talk import is_food
    for yes in ("Is avocado good for you?", "what's for dinner", "how many calories in an egg",
                "best pizza place near us", "Can dogs eat grapes?", "I'm starving"):
        assert is_food(yes), yes
    for no in ("what's the weather", "who won the game", "restart the apple tv", "play the red hot chili peppers",
               "what's eating you", ""):
        assert not is_food(no), no


@pytest.fixture
def spanish_house(monkeypatch, tmp_path):
    _pack(tmp_path, "ana", "Ana", default=True, es=True)
    _pack(tmp_path, "gma", "Gma", topics=["cooking"], es=True, languages=["es"])
    monkeypatch.setattr(voices, "VOICES_DIR", tmp_path)
    voices.reload()
    voices.use_state_file(Path(tempfile.mkdtemp()) / "state.json")
    yield tmp_path
    voices.speak_for_turn(None)
    voices.use_state_file(Path(tempfile.mkdtemp()) / "none.json")
    voices.reload()


def test_a_pack_owns_every_spanish_turn(spanish_house):
    assert voices.owner("weather", "es").id == "gma"
    assert voices.owner("timer_set", "es").id == "gma"
    assert voices.owner("llm", "es", "cuéntame un chiste").id == "gma"
    assert voices.owner("weather", "en") is None
    voices.set_active("gma")
    assert voices.owner("weather", "es") is None, "already speaking"


def test_languages_are_checked(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    (d / "voice.yaml").write_text("name: P\nconsent: {by: p, date: 2026-12-05}\nlanguages: [fr]\n")
    with pytest.raises(voices.PackError):
        voices.load_pack(d)

def test_streamed_reply_speaks_in_the_turn_owner(house, monkeypatch):
    """A chat reply is voiced on ReplySpeaker's thread: it must still use the
    turn's owner, not the house voice (found 2026-12-09)."""
    import threading
    voices.speak_for_turn("bea")
    pack = voices.active()
    seen = []
    th = threading.Thread(target=lambda: seen.append(voices.active().id))
    th.start()
    th.join()
    assert seen == ["ana"], "another thread sees the house voice: the pipeline must name the voice"
    assert pack.id == "bea" and pack.id != voices.house_active().id
    src = Path(answer.__file__).read_text()
    assert 'plan.tone["voice"] = plan.pack.id' in src

def test_unknown_topics_are_refused(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    (d / "voice.yaml").write_text("name: P\nconsent: {by: p, date: 2026-12-05}\ntopics: [knitting]\n")
    with pytest.raises(voices.PackError):
        voices.load_pack(d)


def test_forget_removes_the_pack_and_its_embeddings(house):
    voices.set_active("bea")
    assert [p.id for p in voices.clones_of("BEA")] == ["bea"]
    assert voices.forget("Bea") == ["bea"]
    assert not (house / "bea").exists() and not (house / "bea_en.embedding.npy").exists()
    assert "bea" not in voices.packs() and voices.house_active().id == "ana"
    assert (house / "cy").exists() and voices.forget("nobody") == []


def test_tts_forgets_a_voice_without_a_restart(monkeypatch, tmp_path):
    pytest.importorskip("kokoro_onnx")   # CI's 3.11 job has no TTS packages
    from antigua_core import settings
    settings.configure({})
    import kokoro_tts_server_flask as tts
    v = tts._Voice("gone", {"en": "x", "es": "x"}, {}, {}, {}, {})
    v.emb = {"en": "e", "es": "e"}
    monkeypatch.setitem(tts.VOICES, "gone", v)
    monkeypatch.setattr(tts, "ZONOS_SHORT_DIR", tmp_path)
    (tmp_path / "abc.wav").write_bytes(b"x")
    r = tts.app.test_client().post("/voices/forget", json={"voice": "gone"})
    assert r.json == {"forgot": "gone", "found": True}
    assert "gone" not in tts.VOICES and not (tmp_path / "abc.wav").exists()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "--noconftest", "-p", "no:cacheprovider"]))
