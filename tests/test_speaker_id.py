#!/usr/bin/env python3
"""Pure unit tests for antigua_core.speaker_id — no torch/SpeechBrain needed.

SpeakerProfiles only ever sees plain embedding vectors; these tests use fake
ones to exercise the storage, centroid, and threshold logic in isolation from
the (heavy, primary-only) embedding extraction itself.

Run: python3 tests/test_speaker_id.py   (also works under pytest)
"""

import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core.speaker_id import SpeakerProfiles, cosine_similarity


def _store():
    tmp = Path(tempfile.mkdtemp(prefix="antigua_speaker_test_"))
    return SpeakerProfiles(path=tmp / "profiles.json", min_similarity=0.75)


def main():
    # Identical vectors -> similarity 1.0
    assert cosine_similarity([1, 0, 0], [1, 0, 0]) == 1.0
    # Orthogonal -> 0.0
    assert cosine_similarity([1, 0], [0, 1]) == 0.0
    # Zero vector is handled without a ZeroDivisionError
    assert cosine_similarity([0, 0, 0], [1, 2, 3]) == 0.0

    sp = _store()
    assert sp.enrolled_people() == []
    assert sp.identify([1.0, 0.0, 0.0]) is None  # nothing enrolled yet

    sp.enroll("Alex", [[1.0, 0.0, 0.0], [0.98, 0.02, 0.0], [0.97, 0.03, 0.01]])
    sp.enroll("Katherine", [[0.0, 1.0, 0.0], [0.02, 0.97, 0.01]])
    assert set(sp.enrolled_people()) == {"Alex", "Katherine"}

    # Confident match
    person, score = sp.identify([1.0, 0.0, 0.0])
    assert person == "Alex" and score > 0.99, (person, score)

    # A blend that resembles neither closely enough falls through to None —
    # this is the safety property: ambiguous audio must never guess.
    assert sp.identify([0.5, 0.5, 0.5]) is None

    # Above the floor but too close to call between two people -> None.
    sp_m = SpeakerProfiles(path=sp._path, min_similarity=0.3, min_margin=0.1)
    assert sp_m.identify([0.6, 0.55, 0.0]) is None
    assert sp_m.identify([0.8, 0.3, 0.0])[0] == "Alex"

    # Persistence: a fresh SpeakerProfiles instance over the same path sees
    # the same profiles (matches MemoryStore/ListStore's load-on-init pattern).
    sp2 = SpeakerProfiles(path=sp._path, min_similarity=0.75)
    assert set(sp2.enrolled_people()) == {"Alex", "Katherine"}
    assert sp2.identify([0.0, 1.0, 0.0])[0] == "Katherine"

    # Re-enrolling replaces, not blends
    sp.enroll("Alex", [[0.0, 0.0, 1.0], [0.0, 0.01, 0.99]])
    match = sp.identify([1.0, 0.0, 0.0])
    assert match is None or match[0] != "Alex", match  # old Alex voiceprint is gone

    print("PASS — speaker_id unit suite")


def test_room_noise_guard():
    """A profile that is mostly room noise matches the empty room; the guard
    logs that in "log" mode and rejects it in "on" mode, and real voices
    closer to their profile than to the room still match."""
    sp = SpeakerProfiles(path=Path(tempfile.mkdtemp(prefix="rn_")) / "p.json",
                         min_similarity=0.35, min_margin=0.1)
    sp.enroll("Alex", [[1.0, 0.0, 0.0]])
    sp.enroll("Noisy", [[0.0, 0.7, 0.7]])          # enrolled over a humming room
    room = [0.0, 0.6, 0.8]
    assert sp.identify(room)[0] == "Noisy"          # no guard yet: the room is "Noisy"
    sp.set_room_noise(room, clips=12, made="2026-12-06")
    assert sp.room_noise()["mode"] == "log"
    assert sp.identify(room)[0] == "Noisy"          # log mode changes nothing
    sp.set_room_noise(mode="on")
    assert sp.identify(room) is None                # on: the room is nobody
    assert sp.identify([0.95, 0.1, 0.0])[0] == "Alex"
    assert sp.identify([0.0, 0.9, 0.3])[0] == "Noisy"   # a real voice nearer the profile
    s = sp.scores([1.0, 0.0, 0.0])
    assert s["Alex"] == 1.0 and "_room" in s
    # Survives a reload, and enrolling someone keeps it.
    sp2 = SpeakerProfiles(path=sp._path, min_similarity=0.35, min_margin=0.1)
    sp2.enroll("Sam", [[0.0, 0.0, 1.0]])
    assert SpeakerProfiles(path=sp._path).room_noise()["mode"] == "on"
    try:
        SpeakerProfiles(path=Path(tempfile.mkdtemp()) / "x.json").set_room_noise(mode="on")
        raise AssertionError("mode without a centroid")
    except ValueError:
        pass


if __name__ == "__main__":
    main()
    test_room_noise_guard()
