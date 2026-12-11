#!/usr/bin/env python3
"""antigua_core/lazy_model.py: load on first use, one load at a time, idle
unload only when an idle timeout is set, unload() for standing down.

Run: python3 tests/test_lazy_model.py   (also works under pytest)
"""

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core.lazy_model import LazyModel


def _counting(delay=0.0):
    calls = []

    def load():
        calls.append(1)
        time.sleep(delay)
        return object()
    return calls, load


def test_loads_once():
    calls, load = _counting()
    m = LazyModel("t", load)
    assert not m.loaded and not calls
    a, b = m.get(), m.get()
    assert a is b and len(calls) == 1 and m.loaded


def test_concurrent_get_loads_once():
    calls, load = _counting(0.1)
    m = LazyModel("t", load)
    got = []
    ts = [threading.Thread(target=lambda: got.append(m.get())) for _ in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(calls) == 1 and len({id(g) for g in got}) == 1


def test_sweep_only_with_idle_timeout():
    _, load = _counting()
    keep = LazyModel("keep", load)
    keep.get()
    assert not keep.sweep(now=time.monotonic() + 10**6) and keep.loaded

    idle = LazyModel("idle", load, idle_s=60)
    idle.get()
    assert not idle.sweep(now=time.monotonic() + 30) and idle.loaded
    assert idle.sweep(now=time.monotonic() + 61) and not idle.loaded
    assert not idle.sweep(now=time.monotonic() + 10**6)  # nothing to drop
    idle.get()
    assert idle.loaded                                     # loads again


def test_touch_postpones_unload():
    _, load = _counting()
    m = LazyModel("t", load, idle_s=60)
    m.get()
    m._last_used -= 50
    m.touch()
    assert not m.sweep(now=time.monotonic() + 30)


def test_sweep_skips_a_load_in_progress():
    calls, load = _counting(0.3)
    m = LazyModel("t", load, idle_s=0.01)
    m.warm()
    time.sleep(0.05)                       # loading now, holding the lock
    m._model = object()                    # as if a stale one were still set
    assert not m.sweep(now=time.monotonic() + 10)
    deadline = time.monotonic() + 3
    while m._lock.locked() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert m.loaded and len(calls) == 1


def test_warm_failure_is_retried_by_get():
    state = {"fail": True}

    def load():
        if state["fail"]:
            raise RuntimeError("no model")
        return "ok"
    m = LazyModel("t", load)
    m.warm()
    time.sleep(0.2)                # the background load fails and logs
    assert not m.loaded
    state["fail"] = False
    assert m.get() == "ok"


def test_unload():
    _, load = _counting()
    m = LazyModel("t", load)
    assert m.unload()              # nothing loaded: still fine
    m.get()
    assert m.unload() and not m.loaded


def main():
    test_loads_once()
    test_concurrent_get_loads_once()
    test_sweep_only_with_idle_timeout()
    test_touch_postpones_unload()
    test_sweep_skips_a_load_in_progress()
    test_warm_failure_is_retried_by_get()
    test_unload()
    print("PASS — lazy model suite")


if __name__ == "__main__":
    main()
