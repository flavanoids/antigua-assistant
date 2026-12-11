#!/usr/bin/env python3
"""What the servers say and play unprompted (antigua_core.unprompted):
house voice, alert tone, the right MQTT topics.

Run: python3 tests/test_unprompted.py   (also works under pytest)
"""

import importlib
import sys
from pathlib import Path

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")
settings.configure({})
unprompted = importlib.import_module("antigua_core.unprompted")
voices = importlib.import_module("antigua_core.voices")


def main() -> None:
    """Run the suite."""
    spoken: list[tuple[str, str, dict]] = []
    sent: list[tuple[str, dict]] = []

    def synthesize(text: str, lang: str = "en", **kw: str) -> str:
        spoken.append((text, lang, kw))
        return "" if text == "fail" else "/audio_out/cache_1.wav"

    u = unprompted.Unprompted(
        synthesize=synthesize,
        publish=lambda topic, payload: sent.append((topic, payload)),
        audio_url_for=lambda wav: f"http://host/audio/{Path(wav).name}",
    )
    house = {"voice": voices.default().id, "tone": "alert"}

    assert u.speak("Someone's at the door", "es")
    assert spoken[-1] == ("Someone's at the door", "es", house)
    assert sent[-1] == ("antigua/play", {"audio_url": "http://host/audio/cache_1.wav"})

    assert not u.speak("fail")  # nothing synthesized: nothing sent
    assert len(sent) == 1

    u.play_static("door_chime.wav")
    assert sent[-1] == ("antigua/play", {"audio_url": "http://host/audio/door_chime.wav"})

    u.timer_fired("pasta")
    topic, ring = sent[-1]
    assert topic == "antigua/alarm"
    assert ring["label"] == "pasta"
    assert ring["kind"] == "timer"
    assert ring["audio_url"] == "http://host/audio/cache_1.wav"
    assert len(ring["id"]) == 8
    assert spoken[-1][2] == house
    print("PASS — unprompted suite")


def test_unprompted() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
