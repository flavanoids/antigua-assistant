#!/usr/bin/env python3
"""How a chat turn's messages are written (antigua_core.chat_prompt).

Run: python3 tests/test_chat_prompt.py   (also works under pytest)
"""

import importlib
import sys
from pathlib import Path

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")
settings.configure({})
chat_prompt = importlib.import_module("antigua_core.chat_prompt")
netstatus = importlib.import_module("antigua_core.netstatus")
stores = importlib.import_module("antigua_core.stores")
turn_module = importlib.import_module("antigua_core.turn")


class _Backend:
    """Just what the prompt reads: the timers (none running)."""

    timers = stores.TimerManager()


WEATHER_ASKED: list[str] = []


def weather(transcript: str, _history: list) -> list[str] | None:
    """Weather lines only when the turn mentions it."""
    WEATHER_ASKED.append(transcript)
    return ["WEATHER: 60 and clear"] if "weather" in transcript else None


def main() -> None:
    """Run the suite."""
    turn_module.B = _Backend()
    netstatus.online = lambda: True
    prompt = chat_prompt.ChatPrompt(
        system_prompt=lambda kind: f"PROMPT-{kind}", weather=weather, alerts=lambda: "ALERT: wind"
    )
    turn = chat_prompt.ChatTurn

    # The stable prefix first, then what changes; the user's words with /no_think.
    history = [{"role": "system", "content": "stale"}, {"role": "user", "content": "earlier"}]
    messages, had_weather = prompt.messages(turn("what's the weather"), history)
    system = messages[0]["content"]
    assert system.startswith("PROMPT-full")
    assert (
        system.index("Current date and time")
        < system.index("WEATHER")
        < system.index("ALERT: wind")
    )
    assert had_weather
    assert [m["role"] for m in messages] == ["system", "user", "user"]
    assert messages[-1]["content"] == "what's the weather /no_think"

    # A skill's data replaces the weather; a talk turn has none either.
    system, had_weather = prompt.system_content(turn("weather in rome", extra_context="ROME"), [])
    assert "ROME" in system
    assert "WEATHER" not in system
    assert not had_weather
    settings.CHAT_PROMPT = True
    asked = len(WEATHER_ASKED)
    system, _ = prompt.system_content(turn("weather chat", talk=True), [])
    assert system.startswith("PROMPT-chat")
    assert len(WEATHER_ASKED) == asked

    # Hints ride on the user's message.
    user = prompt.user_content(turn("hola", language="es", turn_hint="be brief\n\nsmile"))
    assert user.startswith("hola\n(They spoke Spanish.")
    assert user.endswith("\n(be brief)\n(smile) /no_think")
    netstatus.online = lambda: False
    assert "The internet has been down" in prompt.user_content(turn("is the internet down"))

    # The backup's small model: no /no_think, no language hints.
    small = chat_prompt.ChatPrompt(
        system_prompt=lambda kind: kind,
        weather=weather,
        alerts=str,
        no_think=False,
        language_hints=False,
    )
    assert small.user_content(turn("hola", language="es", turn_hint="smile")) == "hola\n(smile)"
    print("PASS — chat_prompt suite")


def test_chat_prompt() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
