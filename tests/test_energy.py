#!/usr/bin/env python3
"""energy.py: per-question electricity from a fake sensor ring buffer, the
log (QA turns kept out of totals), and the spoken wording. No sysfs needed.

    python3 tests/test_energy.py
"""

import json
import sys
import time
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

from antigua_core import energy, settings, turn_timing
from antigua_core.intents.sysinfo import parse_sysinfo_request


def _samples(idle_w=40.0, extra_w=0.0, busy=(0, 0), t_end=60.0, step=0.25):
    """Cumulative (t, cpu_J, gpu_J): idle_w all along, plus extra_w (half CPU,
    half GPU) during busy=(t0, t1)."""
    out, cpu, gpu, t = [], 0.0, 0.0, 0.0
    while t <= t_end:
        out.append((t, cpu, gpu))
        w = extra_w if busy[0] <= t < busy[1] else 0.0
        cpu += (idle_w * 0.9 + w / 2) * step
        gpu += (idle_w * 0.1 + w / 2) * step
        t += step
    return out


def test_turn_energy_is_above_the_baseline():
    s = _samples(idle_w=40, extra_w=100, busy=(40, 43))     # 3 s at +100 W = 300 J
    j = energy.turn_joules(s, 40, 48) / settings.ENERGY_WALL_FACTOR
    assert abs(j - 300) < 30, j
    # A busy box (ComfyUI, the display) isn't billed to the question.
    s = _samples(idle_w=90, extra_w=100, busy=(40, 43))
    assert abs(energy.turn_joules(s, 40, 48) / settings.ENERGY_WALL_FACTOR - 300) < 30
    # A turn right after another (a chat follow-up) still measures against idle.
    s = _samples(idle_w=40, extra_w=100, busy=(30, 39.5))
    s2 = [(t, c + (100 * 1.5 if t >= 41.5 else 0), g) for t, c, g in s]   # 2nd turn: +100 W 40-41.5 s
    j = energy.turn_joules(s2, 40, 46) / settings.ENERGY_WALL_FACTOR
    assert abs(j - 150) < 30, j
    # A 0.3 s turn (cached reply) still gets a number.
    assert energy.turn_joules(_samples(idle_w=40), 40.1, 40.4) is not None
    # No history before the turn: no number rather than a wrong one.
    assert energy.turn_joules(_samples(t_end=10), 1, 8) is None


def _write_log(recs):
    path = settings.DATA_DIR / "energy_log.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in recs))


def test_answers_in_plain_words():
    now = time.time()   # seconds apart, not minutes: "today" mustn't straddle midnight
    _write_log([
        {"ts": now - 3, "joules": 350.0, "route": "llm"},
        {"ts": now - 2, "joules": 9999.0, "route": "llm", "qa": True},   # a QA probe
        {"ts": now - 1, "joules": 100.0, "route": "timer"},
    ])
    last = energy.answer("energy_last")
    assert last.startswith("That last one used about as much as a 10-watt LED bulb running for 10 seconds."), last
    assert "would add up to a penny" in last
    today = energy.answer("energy_today")
    assert today.startswith("Today, 2 questions used about as much as a 10-watt LED bulb running for 45 seconds."), today
    assert "less than a tenth of a cent" in today
    month = energy.answer("energy_month")
    assert month.startswith("This month, 2 questions"), month
    for text in (last, today, month):
        assert not any(bad in text for bad in ("J", "kWh", "0.0", "$", "joule", "jsonl", "watt-hour")), text
    _write_log([])
    assert energy.answer("energy_today") == "I haven't measured any questions today yet."


def test_cost_wording():
    assert energy._cost(350).startswith("a tiny fraction of a cent; about 860 answers")
    assert energy._cost(40000) == "about a tenth of a cent"
    assert energy._cost(600000) == "about 2 cents"
    assert energy._cost(350, single=False) == "less than a tenth of a cent"
    assert energy._bulb(2e6) == "a 10-watt LED bulb running for 2 days"


def test_turn_timing_hands_over_the_turn():
    seen = []
    turn_timing.on_finish = lambda t0, t1, route, notes: seen.append((t1 >= t0, route, notes.get("qa")))
    try:
        turn_timing.start()
        turn_timing.set_route("llm")
        turn_timing.note("qa", 1)
        turn_timing.finish()
    finally:
        turn_timing.on_finish = None
    assert seen == [(True, "llm", 1)], seen


def test_parse():
    for text, kind in {
        "how much power did that use": "energy_last",
        "what did that cost in electricity": "energy_last",
        "how much electricity did you use today": "energy_today",
        "how much power does the server use": "energy_today",
        "how much power have you used this month": "energy_month",
        "what does it cost to run you": "energy_month",
        "what's your electric bill": "energy_month",
    }.items():
        assert parse_sysinfo_request(text) == kind, (text, parse_sysinfo_request(text))
    for text in ("how much power does a fridge use", "what did that cost", "what's the energy forecast today",
                 "what's the electricity rate this month", "how much electricity does a dryer use per month",
                 "is the power out"):
        assert parse_sysinfo_request(text) is None, text


def main():
    test_turn_energy_is_above_the_baseline()
    test_answers_in_plain_words()
    test_cost_wording()
    test_turn_timing_hands_over_the_turn()
    test_parse()
    print("PASS — energy suite")


if __name__ == "__main__":
    main()
