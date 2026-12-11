#!/usr/bin/env python3
"""Tests for antigua_core.failover: the backup's takeover decisions, the
primary's deep /health, the code hash and the hand-back body.

Run: python3 tests/test_failover.py   (also works under pytest)
"""

import socket
import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import failover as F


def run(watch, seq, active=False, witness=lambda: True):
    """Feed probes; flip `active` the way the server would. Returns verdicts."""
    out = []
    for ok in seq:
        v = watch.probe(ok, active, witness)
        if v == "activate":
            active = True
        elif v == "deactivate":
            active = False
        out.append(v)
    return out


def test_watch_takes_over_after_two_misses_and_stands_down_after_three_hits():
    w = F.PrimaryWatch(down_after=2, up_after=3)
    assert run(w, [True, False, False, False, True, True, True]) == \
        [None, None, "activate", None, None, None, "deactivate"]


def test_watch_single_miss_is_ignored():
    w = F.PrimaryWatch()
    assert run(w, [False, True, False, True]) == [None] * 4


def test_watch_isolated_backup_does_not_take_over():
    # The 2026-11-15 05:15 case: the backup lost its own network.
    w = F.PrimaryWatch()
    assert run(w, [False, False, False], witness=lambda: False) == [None, "isolated", "isolated"]
    # Network back, primary still down: now it's real.
    assert run(w, [False], witness=lambda: True) == ["activate"]


def test_watch_witness_only_asked_when_deciding():
    calls = []
    w = F.PrimaryWatch()
    run(w, [True, False, True], witness=lambda: calls.append(1) or True)
    assert calls == []


def test_watch_flapping_primary_needs_consecutive_hits():
    w = F.PrimaryWatch()
    assert run(w, [False, False, True, True, False, True, True, True]) == \
        [None, "activate", None, None, None, None, None, "deactivate"]


def test_any_reachable():
    assert F.any_reachable([]) is True            # no witness configured
    assert F.any_reachable(["junk"]) is True       # nothing parseable either
    seen = []
    reach = lambda h, p: seen.append((h, p)) or h == "b"  # noqa: E731
    assert F.any_reachable(["a:1", "b:2"], reach) is True
    assert seen == [("a", 1), ("b", 2)]
    assert F.any_reachable(["a:1"], reach) is False
    assert F.parse_hostport("10.77.0.2:1883") == ("10.77.0.2", 1883)
    assert F.parse_hostport("nohost") is None


def test_tcp_reachable_real_socket():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    assert F.tcp_reachable("127.0.0.1", port)
    srv.close()
    assert not F.tcp_reachable("127.0.0.1", port, timeout=0.5)


def test_llm_health_needs_two_failures_and_caches():
    t = [0.0]
    answers = []
    good = [True]

    def probe():
        answers.append(t[0])
        if not good[0]:
            raise ConnectionError("ollama down")
        return True

    h = F.LlmHealth(probe, interval=5, fail_after=2, clock=lambda: t[0])
    assert h.ok() and answers == [0.0]
    t[0] = 1
    assert h.ok() and answers == [0.0]            # cached
    good[0] = False
    t[0] = 6
    assert h.ok()                                 # one failure: still ok
    t[0] = 12
    assert not h.ok()                             # two in a row
    good[0] = True
    t[0] = 18
    assert h.ok()                                 # one good probe recovers


def test_code_digest_tracks_content():
    d = Path(tempfile.mkdtemp())
    (d / "a.py").write_text("x = 1\n")
    (d / "sub").mkdir()
    (d / "sub" / "b.py").write_text("y = 2\n")
    (d / "__pycache__").mkdir()
    (d / "__pycache__" / "a.cpython.py").write_text("junk")
    one = F.code_digest(d)
    assert len(one) == 12
    (d / "__pycache__" / "a.cpython.py").write_text("other junk")
    assert F.code_digest(d) == one                # caches don't count
    (d / "sub" / "b.py").write_text("y = 3\n")
    assert F.code_digest(d) != one
    assert F.code_digest() == F.code_digest()     # the real package is stable


def test_handback_only_what_changed():
    mem = [{"text": "milk"}]
    lists = {"groceries": ["eggs"]}
    taken = F.snapshot(7, mem, lists)
    exported = []
    export = lambda: exported.append(1) or [{"id": "t1"}]  # noqa: E731
    assert F.handback_body(taken, 7, export, mem, lists) == {}
    assert exported == []                         # not exported when unchanged
    body = F.handback_body(taken, 8, export, mem + [{"text": "bread"}], lists)
    assert body == {"timers": [{"id": "t1"}], "memories": [{"text": "milk"}, {"text": "bread"}]}
    # Key order in the lists doesn't count as a change.
    assert F.handback_body(F.snapshot(1, [], {"a": [], "b": []}), 1, export, [], {"b": [], "a": []}) == {}


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"[ok]   {name}")
    print(f"PASS — failover suite ({len(tests)} tests)")


if __name__ == "__main__":
    main()
