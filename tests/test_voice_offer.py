#!/usr/bin/env python3
"""Tests for a new voice from recordings to "want to switch to it?":
voice_match.py (pitch target and choice) and voice_offer.py (build, ask, answer,
house voice). No ZONOS, TTS or MQTT: their calls are fakes.

Run: python3 tests/test_voice_offer.py
"""

import importlib
import json
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import voice_match as vm
from antigua_core import voice_offer, voices
from antigua_core.intents import voice_switch

voices_skill = importlib.import_module("antigua_core.skills.voices")


def test_match():
    # The pitch tracker reads a plain tone right.
    sr = 24000
    t = np.arange(sr * 2) / sr
    f = vm.f0_track((0.3 * np.sin(2 * np.pi * 200 * t)).astype(np.float32), sr)
    assert len(f) > 50 and abs(np.median(f) - 200) < 6, np.median(f)

    # The 12-06 numbers: reading 205 Hz, chatting 178 Hz -> ~188 Hz, what the user picked.
    aim = vm.target(vm.PitchStats(205, 11.8), vm.PitchStats(178, 11.8))
    assert 186 <= aim.hz <= 190, aim
    assert vm.target(vm.PitchStats(205, 11), None).hz == 205
    try:
        vm.target(None, None)
        raise AssertionError("no recordings, no target")
    except ValueError:
        pass

    # Nearest the target, but never one that lost too much likeness.
    C = vm.Candidate
    cands = [C(0, 0, vm.PitchStats(219, 11.8), 0.69), C(-1.5, 0, vm.PitchStats(188, 11.5), 0.60),
             C(-2.5, 0, vm.PitchStats(188, 11.8), 0.50)]
    assert vm.choose(cands, aim).pitch == -1.5
    assert C(-1.5, 2, vm.PitchStats(1, 1), 0).controls == {"pitch.pitch": -1.5, "pitch.pitch_range": 2}
    assert C(0, 0, vm.PitchStats(1, 1), 0).controls == {}

    # The walk: renders whose pitch falls 12 Hz per -0.5 step; it stops past the
    # target, looks once between, then tries the ranges; the house's pitch.* are dropped.
    seen = []

    def render(text, controls, seed):
        seen.append(dict(controls))
        hz = 220 + 24 * controls.get("pitch.pitch", 0)
        return (0.3 * np.sin(2 * np.pi * hz * t)).astype(np.float32), sr

    real_read = vm.read_audio
    vm.read_audio = lambda p: ((0.3 * np.sin(2 * np.pi * (205 if "EN1" in str(p) else 178) * t))
                               .astype(np.float32), sr)
    m = vm.match("en", {"read": [Path("EN1.wav")], "free": [Path("EN_FREE.wav")]},
                 {"expressive.expressive": 3, "pitch.pitch": -1.5}, render, lambda x, sr: 0.65)
    assert all(c.get("expressive.expressive") == 3 for c in seen)
    assert abs(m.pick.got.hz - m.aim.hz) < 6, m.comment()
    assert {c.range for c in m.tried} == {0, 1, 2}
    assert "auto pitch match" in m.comment()
    vm.read_audio = real_read


def _pack(root: Path, pid: str, default=False, person=None) -> Path:
    d = root / pid
    d.mkdir(parents=True)
    (d / "voice.yaml").write_text(f"# a comment kept\nname: {pid.title()}\ndefault: {str(default).lower()}\n"
                                  f"consent: {{by: {person or pid.title()}, date: 2026-12-07}}\n")
    return d


def test_offer():
    for said, want in [("yes", "yes"), ("Yeah, switch it", "yes"), ("sí, claro", "yes"), ("dale", "yes"),
                       ("no", "no"), ("no thanks", "no"), ("keep this one", "no"),
                       ("maybe later", "later"), ("not now", "later"), ("no, maybe tomorrow", "later"),
                       ("ahorita no", "later"), ("más tarde", "later"),
                       ("what's the weather", None), ("", None)]:
        assert voice_offer.classify(said) == want, (said, voice_offer.classify(said))
    assert voice_switch.parse("use Ana's voice from now on") == ("default", "Ana")
    assert voice_switch.parse("use Ana's voice")[0] == "switch"

    root = Path(tempfile.mkdtemp())
    voices.VOICES_DIR = root
    _pack(root, "eve", default=True)
    _pack(root, "dora")
    voices.reload()
    base = Path(tempfile.mkdtemp())
    audio = base / "audio_out"
    audio.mkdir()
    (audio / "cache_old.wav").write_bytes(b"old house voice")
    (audio / "other.wav").write_bytes(b"kept")
    state = Path(tempfile.mkdtemp()) / "state.json"
    voices.use_state_file(state)

    published, runs, cleared = [], [], []
    noon = datetime(2026, 12, 7, 12, 0).timestamp()
    clock = [noon]

    def run(cmd, **kw):
        runs.append(cmd)
        if "--session" in cmd:     # the build: a new pack appears, JSON last
            _pack(root, "ana")
            return types.SimpleNamespace(returncode=0, stderr="",
                                         stdout="en: auto pitch match: ...\n" + json.dumps(
                                             {"pack": "ana", "name": "Ana", "langs": ["en"], "notes": []}))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    o = voice_offer.VoiceOffers(
        Path(tempfile.mkdtemp()), base, audio,
        synthesize=lambda text, lang, voice: f"/x/{voice}.wav",
        audio_url=lambda w: "http://h/audio/" + Path(w).name,
        publish=lambda topic, p: (published.append((topic, p)),
                                  o.on_ack({"id": p["id"], "accepted": accept[0], "why": "busy"})),
        tts_base="http://127.0.0.1:1/tts", clear_prompt=lambda: cleared.append(1),
        clock=lambda: clock[0], run=run, background=False)
    accept = [False]

    # Built, loaded, the backup synced, then asked at once; a busy kitchen means later.
    o.session_finished(base / "ana_20261207", "en")
    assert "ana" in voices.packs() and cleared
    assert any("--voices-only" in c for c in runs)
    assert published[-1][0] == voice_offer.ASK_TOPIC and "Ana, is ready" in published[-1][1]["text"]
    assert published[-1][1]["audio_url"].endswith("/ana.wav"), "the offer is said in the new voice"
    assert o.offers["ana"]["asked_at"] is None, "not asked while the kitchen was busy"

    # Not overnight.
    clock[0] = datetime(2026, 12, 7, 23, 0).timestamp()
    n = len(published)
    o.tick()
    assert len(published) == n

    # Daytime, kitchen free: asked, once.
    clock[0] = noon + 60
    accept[0] = True
    o.tick()
    conv = published[-1][1]["conversation_id"]
    assert o.offers["ana"]["asked_at"]
    o.tick()
    assert published[-1][1]["conversation_id"] == conv, "asked once"

    # Someone else's turn isn't the answer.
    assert o.answer("other-conv", "yes") is None

    # Yes: Ana is the house voice, the old replies parked, the TTS restarted.
    reply, lang = o.answer(conv, "yes please")
    assert lang == "en" and "this is how I sound" in reply
    assert voices.default().id == "ana" and voices.house_active().id == "ana"
    assert "# a comment kept" in (root / "ana" / "voice.yaml").read_text()
    assert "default: false" in (root / "eve" / "voice.yaml").read_text()
    assert not (audio / "cache_old.wav").exists() and (audio / "other.wav").exists()
    assert list((base / "tts_cache_parked").glob("*/cache_old.wav"))
    assert ["systemctl", "restart", "antigua-tts"] in runs
    assert o.offers["ana"]["answer"] == "yes"
    assert o.answer(conv, "yes") is None, "one answer only"

    # A second offer, unanswered: never asked again.
    _pack(root, "bea")
    voices.reload()
    o.offers["bea"] = {"name": "Bea", "lang": "es", "asked_at": None, "answer": None}
    o.tick()
    assert "Tu nueva voz, Bea" in published[-1][1]["text"]
    clock[0] += voice_offer.ANSWER_TTL_S + 1
    o.tick()
    assert o.offers["bea"]["answer"] == "none"
    n = len(published)
    o.tick()
    assert len(published) == n

    # "Maybe later" ends it too, and says how to get it.
    _pack(root, "cat")
    voices.reload()
    o.offers["cat"] = {"name": "Cat", "lang": "en", "asked_at": None, "answer": None}
    o.tick()
    reply, _ = o.answer(published[-1][1]["conversation_id"], "maybe later")
    assert "use Cat's voice from now on" in reply and o.offers["cat"]["answer"] == "later"
    assert voices.default().id == "ana"

    # ... which works.
    assert "Cat's voice is my voice now" in o.default_by_voice("Cat", "en")
    assert voices.default().id == "cat"
    assert o.default_by_voice("Nobody", "en") is None

    # A re-recording of the same person retires the older pack when the new one is taken.
    _pack(root, "cat_20261208", person="Cat")
    voices.reload()
    o.make_default("cat_20261208")
    assert "cat" not in voices.packs() and list(root.glob("_retired_cat_*"))
    assert voices.default().id == "cat_20261208"


def test_switch_makes_default():
    """On the primary, "switch to X's voice" makes X the house voice (user decision
    2026-12-07); a topic owner keeps its topic whoever the house voice is."""
    from antigua_core import turn
    root = Path(tempfile.mkdtemp())
    voices.VOICES_DIR = root
    _pack(root, "eve", default=True)
    _pack(root, "gran")
    (root / "gran" / "voice.yaml").write_text((root / "gran" / "voice.yaml").read_text() + "topics: [cooking]\n")
    voices.reload()
    voices.use_state_file(Path(tempfile.mkdtemp()) / "state.json")
    made = []
    old_b, old_speak = turn.B, turn.speak
    turn.B = types.SimpleNamespace(voice_offers=types.SimpleNamespace(
        make_default=lambda pid: (made.append(pid), voice_offer.set_default(pid))))
    turn.speak = lambda t, reply, **kw: reply
    try:
        r = voices_skill.handle_switch(turn.Turn("switch to Gran's voice", "c1", 0))
        assert r is not None and made == ["gran"] and voices.default().id == "gran"
        assert voices.owner("recipe") is None, "the house voice owns cooking: it answers"
        r = voices_skill.handle_switch(turn.Turn("switch to Eve's voice", "c2", 0))
        assert made == ["gran", "eve"] and voices.default().id == "eve"
        assert voices.owner("recipe").id == "gran", "cooking stays with its owner"
        assert voices.owner("weather") is None
    finally:
        turn.B, turn.speak = old_b, old_speak


def test_find_heard_spelling():
    """Speech-to-text writes "Evian" for a pack named "Evianne": still found;
    a different name that only looks close ("Grandpa") is not."""
    root = Path(tempfile.mkdtemp())
    voices.VOICES_DIR = root
    _pack(root, "eve", default=True)
    _pack(root, "gran")
    for pid, name in (("eve", "Evianne"), ("gran", "Granny")):
        y = root / pid / "voice.yaml"
        y.write_text(y.read_text().replace(f"name: {pid.title()}", f"name: {name}"))
    voices.reload()
    assert voices.find("Evianne").id == "eve"
    assert voices.find("Evian").id == "eve" and voices.find("Eviane").id == "eve"
    assert voices.find("Granny's").id == "gran"
    assert voices.find("Grandpa") is None and voices.find("Evi") is None


if __name__ == "__main__":
    test_match()
    test_offer()
    test_switch_makes_default()
    test_find_heard_spelling()
    print("test_voice_offer: all passed")
