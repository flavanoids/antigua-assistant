#!/usr/bin/env python3
"""house_now.py: the true facts a chat turn gets (grounded chat, Phase 1).

Run: python3 tests/test_house_now.py   (also works under pytest)
"""

import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import house_now

TUE_1345 = datetime(2026, 12, 8, 13, 45)


def test_lines_and_facts():
    snap = house_now.HouseNow(house_now.Sources(
        weather=lambda: (55, "cloudy", "Outside it's 55°F and cloudy, high 57, low 50."),
        music=lambda: house_now.music_line("This is Flowers by Miley Cyrus."),
        display=lambda: house_now.display_line({"clock_mode": True, "takeover": None}),
        timers=lambda: "No active timers or alarms."))
    snap.refresh()
    assert snap.lines(TUE_1345) == [
        "It's Tuesday, 1:45 in the afternoon.", "Outside it's 55°F and cloudy, high 57, low 50.",
        "Playing now: Flowers by Miley Cyrus.", "The kitchen display shows the photo clock.",
        "No active timers or alarms."], snap.lines(TUE_1345)
    hint = snap.hint(TUE_1345)
    assert hint.startswith(house_now.HINT_HEAD) and "1:45 in the afternoon" in hint
    assert "56°F" not in hint and "photo clock" not in hint   # facts() only, not said to the model
    f = snap.facts(TUE_1345)
    assert (f.temp_f, f.sky, f.now) == (55, "cloudy", TUE_1345)
    assert "The kitchen display shows the photo clock." in f.house


def test_failures_and_staleness():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("down")
        return "Playing now: X."

    snap = house_now.HouseNow(house_now.Sources(music=flaky))
    snap.refresh()
    snap.refresh()                       # a failure keeps the last good line
    assert "Playing now: X." in snap.lines(TUE_1345)
    snap._lines["music"].at = time.time() - house_now.STALE_S - 1
    assert "Playing now: X." not in snap.lines(TUE_1345)   # too old: left out, not guessed
    assert house_now.HouseNow(house_now.Sources()).facts().temp_f is None


def test_phrasing():
    assert house_now.daypart(7) == "morning" and house_now.daypart(19) == "evening"
    assert house_now.daypart(23) == "night" and house_now.daypart(2) == "night"
    assert house_now.music_line("Nothing's playing right now.") == "No music is playing."
    assert house_now.music_line("I couldn't reach the music server.") == ""
    assert house_now.music_line("Paused: Flowers by Miley Cyrus.").startswith("The music is paused")
    assert "recipe card (Pancakes)" in house_now.display_line({"takeover": {"kind": "recipe", "title": "Pancakes"}})
    assert house_now.display_line({"clock_mode": False}) == "The kitchen display shows the dashboard."


if __name__ == "__main__":
    test_lines_and_facts()
    test_failures_and_staleness()
    test_phrasing()
    print("PASS")
