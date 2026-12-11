#!/usr/bin/env python3
"""The satellite's failover debounce (antigua_satellite.PrimaryWatch): one
missed health check is a blip, three in a row are an outage. No services.

Run: python3 tests/test_satellite.py   (also works under pytest)
"""

import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp files under a dir deleted at exit

sys.path.insert(0, str(Path(__file__).parent.parent))

from antigua_satellite import (
    PrimaryWatch,
    SatelliteAlarmStore,
    _antigua_vol_args,
    current_volume_pct,
)


def feed(results):
    w = PrimaryWatch(misses=3, hits=2)
    return [w.probe(r) for r in results]


def test_blips_never_fail_over():
    # The 2026-10-15 pattern: single misses between good probes.
    assert feed([True, False, True, False, False, True, True]) == [None] * 7


def test_outage_and_restore():
    out = feed([False, False, False, False, True, False, True, True, True])
    assert out == [None, None, "down", None, None, None, None, "up", None], out


def test_volume_by_kind():
    # 2026-10-30: the night-hours speaking volume is gone; speech is flat all day.
    import antigua_satellite as sat
    sat.ANTIGUA_VOLUME_PCT = 70
    sat.ALARM_VOLUME_PCT = 75
    assert current_volume_pct(kind="speech") == 70
    assert current_volume_pct(kind="alarm") == 75
    assert _antigua_vol_args(kind="speech") == ["--volume", "45875"]
    assert _antigua_vol_args(kind="alarm") == ["--volume", "49152"]


def test_satellite_alarm_store():
    import tempfile
    import time

    tmp_dir = tempfile.mkdtemp()
    store_file = Path(tmp_dir) / "satellite_alarms.json"

    store = SatelliteAlarmStore(path=store_file, grace_seconds=5.0)
    t0 = time.time()

    alarms = [
        {"id": "a1", "label": "morning alarm", "kind": "alarm", "fires_at": t0 + 10.0},
        {"id": "a2", "label": "pasta timer", "kind": "timer", "fires_at": t0 + 20.0},
    ]
    store.update_schedule(alarms)

    # Check persistence and reload
    store2 = SatelliteAlarmStore(path=store_file, grace_seconds=5.0)
    assert len(store2._alarms) == 2
    assert "a1" in store2._alarms
    assert "a2" in store2._alarms

    # Before fires_at: nothing due
    assert store.check_due_offline(now=t0 + 9.0) == []
    # At fires_at (within grace period): still waiting on server
    assert store.check_due_offline(now=t0 + 10.0) == []
    assert store.check_due_offline(now=t0 + 14.9) == []

    # At fires_at + 5.0 (grace period elapsed): server missed it, due for offline ringing
    due = store.check_due_offline(now=t0 + 15.0)
    assert len(due) == 1
    assert due[0]["id"] == "a1"
    assert due[0]["label"] == "morning alarm"

    # Repeated check does not re-fire
    assert store.check_due_offline(now=t0 + 16.0) == []

    # Server arrives on time for a2: mark_server_handled cancels offline fallback
    store.mark_server_handled("a2", "pasta timer")
    assert store.check_due_offline(now=t0 + 30.0) == []


def _rings(kind: str) -> int:
    """How many times _alarm_loop rings, with no sound and no waiting."""
    import antigua_satellite as sat
    played, acks = [], []
    saved = (sat._play_until, sat.mqtt_publish, sat.ALARM_SOUND,
             sat._ALARM_REPEAT_S, sat._ALARM_MAX_S,
             sat._REPEAT_TIMERS, sat._REPEAT_ALARMS)
    sat._play_until = lambda cmd, ev, limit_s=None: bool(played.append(cmd) or True)
    sat.mqtt_publish = lambda topic, payload: acks.append(topic)
    sat.ALARM_SOUND = Path(__file__)          # exists, so each ring plays it once
    sat._ALARM_REPEAT_S, sat._ALARM_MAX_S = 0.0002, 0.001   # an alarm rings ~5 times
    try:
        sat._alarm_loop("", "5 minute timer", kind=kind, fire_id=f"t-{kind}")
    finally:
        (sat._play_until, sat.mqtt_publish, sat.ALARM_SOUND,
         sat._ALARM_REPEAT_S, sat._ALARM_MAX_S,
         sat._REPEAT_TIMERS, sat._REPEAT_ALARMS) = saved
    assert acks == ["antigua/alarm_ack"], acks
    return len(played)


def test_timer_rings_once():
    # Both timers and alarms ring once by default
    assert _rings("timer") == 1
    assert _rings("alarm") == 1
    # When repeating is enabled, alarms keep ringing until stopped
    import antigua_satellite as sat
    sat._REPEAT_ALARMS = True
    assert _rings("alarm") > 1


def main():
    test_blips_never_fail_over()
    test_outage_and_restore()
    test_volume_by_kind()
    test_satellite_alarm_store()
    test_timer_rings_once()
    print("PASS — satellite suite")


if __name__ == "__main__":
    main()


def _wav(rate=44100, seconds=0.2, value=1000):
    import io
    import struct
    import wave
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<h", value) * int(rate * seconds))
    return b.getvalue()


def test_reply_chunks_share_one_stream():
    """2026-12-06: the chunks of a reply play through one paplay with a 0.1 s
    join, not a new paplay per chunk after a 0.18 s sleep; a chunk in another
    format (a Kokoro fallback) gets its own stream; done is sent once."""
    import threading
    import time as _time
    import antigua_satellite as sat

    procs, done = [], []

    class FakeStdin:
        def __init__(self):
            self.data = b""

        def write(self, d):
            self.data += d

        def close(self):
            pass

    class FakeProc:
        def __init__(self, cmd, **kw):
            self.cmd, self.stdin, self.stderr, self.returncode = cmd, FakeStdin(), None, None
            procs.append(self)

        def poll(self):
            return self.returncode

        def wait(self):
            self.returncode = 0

    files = {"a": _wav(), "b": _wav(), "k": _wav(rate=24000)}

    class FakeResp:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=1024):   # a second call goes on where the first stopped
            while self.data:
                part, self.data = self.data[:chunk_size], self.data[chunk_size:]
                yield part

    class FakeSession:
        def get(self, url, **kw):
            return FakeResp(files[url])

    saved = (sat.subprocess.Popen, sat._satellite_session, sat.mqtt_publish, sat._antigua_vol_args)
    sat.subprocess.Popen, sat._satellite_session = FakeProc, FakeSession()
    sat.mqtt_publish = lambda topic, payload: done.append(topic)
    sat._antigua_vol_args = lambda **kw: []
    try:
        for url in ("a", "b", "k"):
            sat._play_queue.put(url)
        t = threading.Thread(target=sat._play_queue_worker, daemon=True)
        t.start()
        deadline = _time.time() + 5
        while not done and _time.time() < deadline:
            _time.sleep(0.02)
    finally:
        sat.subprocess.Popen, sat._satellite_session, sat.mqtt_publish, sat._antigua_vol_args = saved
    assert done == ["antigua/done"], done
    assert len(procs) == 2, [p.cmd for p in procs]          # a+b joined, k on its own
    pcm = int(44100 * 0.2) * 2
    gap = int(sat.REPLY_JOIN_GAP_S * 44100) * 2
    assert len(procs[0].stdin.data) == 2 * pcm + gap, len(procs[0].stdin.data)
    assert "24000" in procs[1].cmd
