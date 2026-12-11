#!/usr/bin/env python3
"""Speaker ID never takes a playing clone for its person (voice packs Phase 4).

Run: python3 tests/test_echo_gate.py
"""

import sys
import wave
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

import pytest

from antigua_core import echo_gate as g, voices


def _wav(path, seconds, rate=24000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return str(path)


@pytest.fixture(autouse=True)
def _fresh():
    g.reset()
    yield
    g.reset()


def test_a_clone_playing_blocks_only_its_person(tmp_path):
    a = _wav(tmp_path / "cache_a.wav", 3.0)
    g.note_file(a, "Ana")
    g.note_published("http://x:9393/audio/cache_a.wav", now=100.0)
    assert g.heard_clone_of("ana", 101.0, 102.0), "during"
    assert g.heard_clone_of("Ana", 103.5, 105.0), "in the tail"
    assert not g.heard_clone_of("ana", 104.5, 106.0), "after the tail"
    assert not g.heard_clone_of("bea", 101.0, 102.0), "someone else's voice"
    assert not g.heard_clone_of("ana", 90.0, 99.0), "before"


def test_queued_chunks_play_one_after_another(tmp_path):
    for n in ("c1", "c2"):
        g.note_file(_wav(tmp_path / f"{n}.wav", 2.0), "ana")
    g.note_published("u/c1.wav", now=0.0)
    g.note_published("u/c2.wav", now=0.1)        # published at once, plays after c1
    assert g.heard_clone_of("ana", 4.5, 4.6)


def test_other_audio_opens_nothing(tmp_path):
    g.note_published("u/door_chime.wav", now=0.0)
    g.note_file(_wav(tmp_path / "k.wav", 2.0), None)   # Kokoro / built-in voice: nobody's clone
    g.note_published("u/k.wav", now=0.0)
    assert not g.heard_clone_of("ana", 0.0, 1.0)


def test_an_alarm_holds_until_stopped(tmp_path):
    g.note_file(_wav(tmp_path / "al.wav", 3.0), "ana")
    g.note_published("u/al.wav", now=0.0, hold_s=300)
    assert g.heard_clone_of("ana", 60.0, 62.0), "still ringing"
    g.stopped(now=70.0)
    assert not g.heard_clone_of("ana", 72.0, 74.0)


def test_pack_person_defaults_to_consent(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    (d / "voice.yaml").write_text("name: P\nconsent: {by: ana, date: 2026-12-05}\n")
    assert voices.load_pack(d).person == "ana"
    (d / "voice.yaml").write_text("name: P\nperson: Ana B\nconsent: {by: ana, date: 2026-12-05}\n")
    assert voices.load_pack(d).person == "Ana B"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "--noconftest", "-p", "no:cacheprovider"]))
