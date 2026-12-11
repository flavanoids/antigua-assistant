#!/usr/bin/env python3
"""MQTT topics and their handlers (antigua_core.mqtt_routes).

Run: python3 tests/test_mqtt_routes.py   (also works under pytest)
"""

import importlib
import sys
import time
from pathlib import Path
from types import SimpleNamespace

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")
settings.configure({})
mqtt_routes = importlib.import_module("antigua_core.mqtt_routes")
timers_skill = importlib.import_module("antigua_core.skills.timers")


def msg(topic: str, payload: bytes) -> SimpleNamespace:
    """A paho message."""
    return SimpleNamespace(topic=topic, payload=payload)


def main() -> None:
    """Run the suite."""
    got: list[tuple[str, dict]] = []
    router = mqtt_routes.MqttRouter()
    router.on("a/one", lambda p: got.append(("one", p)))
    router.on("a/boom", lambda _p: 1 / 0)

    # Every (re)connect subscribes to every topic, QoS 1.
    subscribed: list = []
    router.on_connect(SimpleNamespace(subscribe=subscribed.append), None, {}, 0)
    assert subscribed == [[("a/one", 1), ("a/boom", 1)]]

    # JSON objects reach their handler; empty is {}; anything else is ignored.
    router.on_message(None, None, msg("a/one", b'{"x": 1}'))
    router.on_message(None, None, msg("a/one", b""))
    router.on_message(None, None, msg("a/one", b"not json"))
    router.on_message(None, None, msg("a/one", b"[1, 2]"))
    router.on_message(None, None, msg("a/other", b"{}"))
    assert got == [("one", {"x": 1}), ("one", {})]

    # A failing handler is logged, not raised into paho's thread.
    router.on_message(None, None, msg("a/boom", b"{}"))

    # The shared handlers.
    timers_skill.note_alarm_fired("pasta", "timer", None, "f1")
    mqtt_routes.alarm_acked({"id": "f1"})
    assert timers_skill._ringing["f1"]["acked"] is not None
    rewound: list[float] = []
    duck = mqtt_routes.rewind_after_duck(SimpleNamespace(on_unducked=rewound.append))
    duck({"since": "12.5"})
    duck({"since": None})
    duck({"since": "soon"})
    deadline = time.time() + 2
    while not rewound and time.time() < deadline:
        time.sleep(0.01)
    assert rewound == [12.5]
    print("PASS — mqtt_routes suite")


def test_mqtt_routes() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
