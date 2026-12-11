"""Vinyl recognition (kitchen-mic/bridge/vinyl.py) + the server's vinyl_state."""

import asyncio
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kitchen-mic" / "bridge"))
sys.path.insert(0, str(ROOT / "server"))

import vinyl
from antigua_core import vinyl_state

CHUNK_S = 0.064
CHUNK = int(vinyl.SAMPLE_RATE * CHUNK_S)


def _chunk(loud: bool) -> bytes:
    amp = 3000 if loud else 20
    t = np.arange(CHUNK) / vinyl.SAMPLE_RATE
    return (amp * np.sin(2 * np.pi * 440 * t)).astype(np.int16).tobytes()


SHAZAM_HIT = {
    "matches": [{"offset": 30.0}],
    "track": {
        "title": "Song One", "subtitle": "The Band",
        "images": {"coverart": "https://img/1.jpg"},
        "sections": [{"metadata": [{"title": "Album", "text": "First LP"},
                                   {"title": "Released", "text": "1979"}]}],
    },
}


class FakeMqtt:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload):
        self.sent.append((topic, payload))

    def tracks(self):
        return [json.loads(p) for t, p in self.sent if t == vinyl.topics()["track"]]


class FakeVad:
    def __init__(self, prob=0.1):
        self.prob = prob

    def reset_states(self):
        pass

    def predict(self, frame, frame_size=480):
        return self.prob


class FakeRecogniser:
    proxy = "socks5h://127.0.0.1:1080"

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    async def identify(self, wav):
        self.calls += 1
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def get(self, url, params=None):
        if "deezer" in url:
            return json.dumps({"data": [{"title": "Song One", "duration": 200,
                                         "artist": {"name": "The Band"}}]}).encode()
        return b"\xff\xd8cover"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def rig(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(vinyl.time, "time", clock)
    mqtt = FakeMqtt()
    pending = []
    listener = vinyl.VinylListener({"loud_rms": 250}, mqtt, "http://x", pending.append,
                                   lambda: FakeVad())
    listener._tv_playing = lambda: _async(False)
    listener._send_state = lambda body: _async(None)

    def run(seconds, loud=True, muted=False):
        for _ in range(int(seconds / CHUNK_S)):
            clock.now += CHUNK_S
            listener.feed(_chunk(loud), muted=muted)
            while pending:
                asyncio.run(pending.pop(0))

    return listener, mqtt, clock, run


async def _async(value):
    return value


# ── pure helpers ─────────────────────────────────────────────────────────────


def test_parse_shazam_reads_title_album_and_offset():
    song = vinyl.parse_shazam(SHAZAM_HIT, clip_start=100.0)
    assert (song.title, song.artist, song.album, song.year) == ("Song One", "The Band", "First LP", "1979")
    assert song.offset_s == 30.0 and song.cover_url == "https://img/1.jpg"
    assert vinyl.parse_shazam({"matches": []}, 0) is None


def test_pick_duration_wants_the_same_song():
    song = vinyl.Song(title="Song One (Remastered)", artist="The Band")
    hits = [{"title": "Other", "duration": 99, "artist": {"name": "The Band"}},
            {"title": "Song One", "duration": 200, "artist": {"name": "The Band"}}]
    assert vinyl.pick_duration(hits, song) == 200
    assert vinyl.pick_duration([{"title": "Song One", "duration": 5,
                                 "artist": {"name": "Someone Else"}}], song) is None


def test_activity_window_slides():
    a = vinyl.Activity(10.0)
    for i in range(20):
        a.add(float(i), 1.0, loud=i >= 10)
    assert a.covered() == pytest.approx(11.0)
    assert a.loud_fraction() == pytest.approx(10 / 11)


# ── the listener ─────────────────────────────────────────────────────────────


def test_quiet_room_never_checks(rig):
    listener, mqtt, _, run = rig
    listener.recogniser = FakeRecogniser([SHAZAM_HIT])
    run(120, loud=False)
    assert listener.recogniser.calls == 0 and mqtt.sent == []


def test_music_is_named_then_cleared_after_silence(rig):
    listener, mqtt, _, run = rig
    listener.recogniser = FakeRecogniser([SHAZAM_HIT])
    run(16)
    assert listener.recogniser.calls == 1
    track = mqtt.tracks()[0]
    assert track["replace"] and track["source"] == "Vinyl"
    assert (track["title"], track["artist"], track["album"]) == ("Song One", "The Band", "First LP")
    assert track["duration_s"] == 200
    assert (vinyl.TOPIC_COVER, b"\xff\xd8cover") in mqtt.sent
    run(30)
    assert any(t == vinyl.TOPIC_PROGRESS for t, _ in mqtt.sent)
    run(vinyl.SILENCE_STOP_S + 2, loud=False)
    assert mqtt.tracks()[-1] == {"replace": True, "playing": False}


def test_misses_back_off(rig):
    listener, _, _, run = rig
    listener.recogniser = FakeRecogniser([])
    run(16)
    assert listener.recogniser.calls == 1
    run(50)
    assert listener.recogniser.calls == 1     # 1 min back-off
    run(15)
    assert listener.recogniser.calls == 2
    run(110)
    assert listener.recogniser.calls == 2     # then 2 min
    run(15)
    assert listener.recogniser.calls == 3


def test_speech_is_never_sent(rig):
    listener, _, _, run = rig
    listener.recogniser = FakeRecogniser([SHAZAM_HIT])
    listener._vad = FakeVad(prob=0.95)
    run(30)
    assert listener.recogniser.calls == 0


def test_tv_playing_skips(rig):
    listener, _, _, run = rig
    listener.recogniser = FakeRecogniser([SHAZAM_HIT])
    listener._tv_playing = lambda: _async(True)
    run(30)
    assert listener.recogniser.calls == 0


def test_proxy_down_skips_and_backs_off(rig):
    listener, mqtt, _, run = rig
    listener.recogniser = FakeRecogniser([vinyl.ProxyDown("refused"), SHAZAM_HIT])
    run(16)
    assert listener.recogniser.calls == 1 and mqtt.tracks() == []
    run(30)
    assert listener.recogniser.calls == 1


def test_other_playback_blocks_and_takes_over(rig):
    listener, mqtt, _, run = rig
    listener.recogniser = FakeRecogniser([SHAZAM_HIT])
    listener.on_mqtt(vinyl.topics()["audible"], b"1")
    run(30)
    assert listener.recogniser.calls == 0
    listener.on_mqtt(vinyl.topics()["audible"], b"0")
    run(16)
    assert len(mqtt.tracks()) == 1
    listener.on_mqtt(vinyl.TOPIC_PLAYING, b"1")   # AirPlay starts: drop quietly
    run(5)
    assert listener._song is None and len(mqtt.tracks()) == 1


def test_antigua_talking_is_not_the_record_ending(rig):
    listener, mqtt, _, run = rig
    listener.recogniser = FakeRecogniser([SHAZAM_HIT])
    run(16)
    run(vinyl.SILENCE_STOP_S + 5, muted=True)
    assert listener._song is not None and len(mqtt.tracks()) == 1


def test_next_song_after_the_expected_end(rig):
    listener, mqtt, _, run = rig
    second = json.loads(json.dumps(SHAZAM_HIT))
    second["track"]["title"] = "Song Two"
    second["matches"][0]["offset"] = 5.0
    listener.recogniser = FakeRecogniser([SHAZAM_HIT, second])
    run(16)                        # matched 30 s into a 200 s song
    run(200 - 30 + vinyl.END_GRACE_S)
    assert [t.get("title") for t in mqtt.tracks()] == ["Song One", "Song Two"]


# ── server side ──────────────────────────────────────────────────────────────


def test_vinyl_state_speaks_and_clears():
    vinyl_state.set_state({"title": "Song One", "artist": "The Band", "album": "First LP"})
    assert vinyl_state.spoken() == "This is Song One by The Band, from First LP, on the record player."
    vinyl_state.set_state({})
    assert vinyl_state.spoken() is None
    vinyl_state.set_state({"title": "x" * 500, "artist": "y"})
    assert len(vinyl_state.current()["title"]) == 120
    vinyl_state.set_state({})
