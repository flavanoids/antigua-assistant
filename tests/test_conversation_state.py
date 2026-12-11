#!/usr/bin/env python3
"""The pipeline's between-turn state (antigua_core/conversation_state.py).

Checks expiry, that deleting a swept key is harmless, that every map is
reachable from sweep_all(), and that turn threads can write while the
cleanup loop sweeps without the "dictionary changed size during iteration"
error a plain dict gives.

    python3 tests/test_conversation_state.py      # also works under pytest
"""

import importlib
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "server"))
os.environ["ANTIGUA_CONFIG"] = str(REPO / "server" / "config" / "server.example.yaml")
importlib.import_module("_isolated")  # temp data dir; must precede antigua_core
state = importlib.import_module("antigua_core.conversation_state")
pipeline = importlib.import_module("antigua_core.pipeline")
timers_skill = importlib.import_module("antigua_core.skills.timers")
repeat_after_me = importlib.import_module("antigua_core.skills.repeat_after_me")


def test_sweep_drops_only_expired():
    m = state.ExpiringMap("test_expiry")
    now = time.time()
    m["old"] = {"expires": now - 1}
    m["new"] = {"expires": now + 60}
    m["float"] = now - 1
    m["zero"] = 0.0
    m["forever"] = {"lang": "es"}
    assert m.sweep(now) == 3
    assert set(m) == {"new", "forever"}


def test_delete_missing_key_is_harmless():
    m = state.ExpiringMap("test_delete")
    m["a"] = {"expires": 0}
    m.sweep()
    del m["a"]  # the sweep got there first
    assert m.pop("a", None) is None
    assert "a" not in m


def test_sweep_all_reaches_every_map():
    a, b = state.ExpiringMap("test_all_a"), state.ExpiringMap("test_all_b")
    a["x"] = b["y"] = {"expires": time.time() - 1}
    assert state.sweep_all() >= 2
    assert not a
    assert not b


def test_pipeline_state_is_swept_by_cleanup_pending():
    timers_skill._pending_set["c1"] = {"kind": "timer", "expires": time.time() - 1}
    state.languages["c1"] = {"lang": "es", "expires": time.time() + 60}
    repeat_after_me._pending_repeat["c1"] = time.time() - 1
    pipeline.cleanup_pending()
    assert "c1" not in timers_skill._pending_set
    assert "c1" not in repeat_after_me._pending_repeat
    assert state.language_of("c1") == "es"


def test_writers_and_sweeper_run_together():
    m = state.ExpiringMap("test_threads")
    stop = threading.Event()

    def writer(n):
        i = 0
        while not stop.is_set():
            key = f"{n}-{i % 500}"
            m[key] = {"expires": time.time() + (-1 if i % 2 else 60)}
            if i % 3 == 0:
                del m[key]
            m.get(key)
            i += 1

    def sweeper():
        while not stop.is_set():
            m.sweep()
            list(m.items())
            list(m.values())

    with ThreadPoolExecutor(5) as pool:
        futures = [pool.submit(writer, n) for n in range(4)] + [pool.submit(sweeper)]
        time.sleep(1.0)
        stop.set()
        for future in futures:
            future.result()  # re-raises anything a thread hit


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
