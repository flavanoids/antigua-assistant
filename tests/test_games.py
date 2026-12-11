#!/usr/bin/env python3
"""Games on the display (PinedaView ADR 0051): the intent parser and
the pipeline route end to end against a fake pineda-web.

Run: python3 tests/test_games.py   (also works under pytest)
"""

import sys
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))
sys.path.insert(0, str(Path(__file__).parent))

from antigua_core import pineda, pipeline
from antigua_core.intents.games import (
    GAME_WORDS, parse_game_bare, parse_game_request, set_game_words)
from test_pineda import make_backend


class FakeGames:
    """pineda-web's game tools, as far as Antigua sees them."""

    def __init__(self):
        self.calls = []
        self.takeover = None
        self.saved = False

    def game_play(self, game, fresh=False):
        self.calls.append(("play", game, fresh))
        if "zelda" in game.lower():
            raise pineda.PinedaError("game_play: no such game", "unknown_game",
                                     {"error": "unknown_game", "games": ["Tetris Zero"]})
        resumed = self.saved and not fresh
        self.takeover = {"card": {"kind": "game", "game": "tetris-zero",
                                  "title": "Tetris Zero", "paused": False}}
        return {"game": "tetris-zero", "name": "Tetris Zero", "resumed": resumed}

    def game_control(self, action):
        self.calls.append(("control", action))
        if self.takeover is None:
            raise pineda.PinedaError("game_control: none", "no_game", {"error": "no_game"})
        card = self.takeover["card"]
        if action == "exit":
            self.takeover, self.saved = None, True
            return {"game": card["game"], "name": card["title"], "action": action, "changed": True}
        paused = action == "pause"
        changed = card["paused"] != paused
        card["paused"] = paused
        return {"game": card["game"], "name": card["title"], "action": action, "changed": changed}


def test_parser():
    set_game_words(["Tetris Zero", "Dr. Mario"])
    assert {"tetris", "tetris zero", "dr mario", "mario"} <= GAME_WORDS
    assert parse_game_request("Alexa, let's play Tetris.") == ("play", "Tetris")
    assert parse_game_request("play dr mario") == ("play", "dr mario")
    assert parse_game_request("start a new game of tetris") == ("fresh", "tetris")
    assert parse_game_request("pause the game") == ("pause", "")
    assert parse_game_request("unpause tetris") == ("resume", "tetris")
    assert parse_game_request("I'm done playing") == ("exit", "")
    for music in ("play the tetris theme", "play tetris music", "pause the music",
                  "stop playing", "play taylor swift", "who won the game"):
        assert parse_game_request(music) is None, music
    assert parse_game_bare("Pause.") == "pause"
    assert parse_game_bare("resume") == "resume"
    assert parse_game_bare("I'm done") == "exit"
    assert parse_game_bare("next") is None


def test_route():
    fake = FakeGames()
    pipeline.init(make_backend(fake, []))

    def say(text):
        return pipeline.dispatch_text(text, conversation_id="game", quiet=True)["response"]

    assert say("let's play tetris") == "Here's Tetris Zero. Grab the controller."
    assert fake.calls[-1] == ("play", "tetris", False)
    assert say("pause the game") == "Paused."
    assert say("pause") == "It's already paused."         # bare, while it's up
    assert say("resume") == "Get ready."
    assert say("resume the game") == "It's not paused."
    assert say("quit") == "Saved. You can pick up where you left off next time."
    assert fake.takeover is None
    # Nothing up: a bare "pause" isn't the game's any more.
    n = len(fake.calls)
    say("pause")
    assert len(fake.calls) == n
    assert say("exit the game") == "There's no game up right now."
    assert say("play tetris") == "Here's Tetris Zero, right where you left off. Get ready."
    assert say("start a new game of tetris") == "Starting a new game of Tetris Zero."
    assert fake.calls[-1] == ("play", "tetris", True)
    set_game_words(["Zelda"])
    assert say("play zelda") == "I don't have zelda. I have Tetris Zero."


def test_display_down():
    pipeline.init(make_backend(None, []))
    r = pipeline.dispatch_text("let's play tetris", conversation_id="g2", quiet=True)
    assert r["response"] == "I can't reach the display from here."


def main():
    test_parser()
    test_route()
    test_display_down()
    print("PASS — games suite")


if __name__ == "__main__":
    main()
