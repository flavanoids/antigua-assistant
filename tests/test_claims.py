#!/usr/bin/env python3
"""claims.py: what a chat reply says about the world right now, and whether the
turn's facts back it (the grounded chat design notes). Lines from the
2026-12-05..08 logs and probes.

Run: python3 tests/test_claims.py   (also works under pytest)
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import claims

DEC_1345 = claims.Facts(now=datetime(2026, 12, 8, 13, 45), temp_f=55, sky="cloudy")


def kinds(s):
    return [c.kind for c in claims.find(s)]


def test_finds_claims():
    for s, kind in [("Doing great, just buzzing in this Phoenix heat!", "weather"),
                    ("A este tiempo del año en Phoenix, no hay nada mejor que algo lejos del calor.", "weather"),
                    ("It's so hot today.", "weather"), ("Hace calor, ¿no?", "weather"),
                    ("The sun just peeked over the horizon in Phoenix.", "weather"),
                    ("Morning! Just fine, actually.", "daypart"), ("But hey, good evening!", "daypart"),
                    ("The kitchen display just popped up a recipe.", "house"),
                    ("Keeping things smooth while you two get your hands dirty in the garden.", "event"),
                    ("¿Vamos a ese nuevo mercado en la zona 22?", "place"),
                    ("Luego podemos ir a la playa.", "place"),
                    ("Welcome back, you look like you could use a drink.", "perception"),
                    ("I'm buzzing, because the kitchen is finally quiet.", "event"),
                    ("I just checked the kitchen display.", "event"),
                    ("Acabo de escuchar que hay un partido.", "event"),
                    ("A Tuesday when the sun's doing its best to distract everyone.", "weather"),
                    ("You sound like you could use a nap after that long walk.", "perception"),
                    ("A warm hug on a chilly Tuesday morning.", "daypart"),
                    ("I hope that walk didn't involve too much wind.", "event"),
                    ("You must be tired after that long drive.", "event"),
                    ("Hay un taco stand nuevo en la zona que suena increíble.", "place")]:
        assert kind in kinds(s), (s, kinds(s))


def test_not_claims():
    for s in ["I love hot sauce.", 'Here\'s "Wonderful Tonight" by Eric Clapton.',
              'Have you heard "Good Vibrations"? It\'s a sunny record.',
              "I'd make a big pot of mole.", "Hope you two are having a good one too.",
              "Not much, just hanging around while you guys do whatever it is you do.",
              "I'm doing great, since someone just asked me how it is!", "Winter is my favorite season.",
              "You look up 23 random facts a month.", "I heard you loud and clear.",
              "When you look up, you see that scattered light.", "Did you go for a walk today?",
              "A long walk is good for the head.", "How was your drive?",
              "So, what's on the menu for dinner tonight?",
              "A song that makes you feel like you're already on the beach.",
              "It wraps you up like a warm blanket, no matter what's going on outside."]:
        assert not kinds(s), (s, kinds(s))


def test_backed_by_facts():
    bad = lambda s: [c.kind for c in claims.unsupported(s, DEC_1345)]   # noqa: E731
    assert bad("Doing great, just buzzing in this Phoenix heat!") == ["weather"]
    assert bad("Morning! Just fine.") == ["daypart"]
    assert bad("It's cloudy and 55 degrees out today.") == []
    assert bad("It's 72 degrees out today.") == ["weather"]
    assert bad("Good afternoon!") == []
    assert bad("¿Vamos a la playa?") == ["place"]
    assert claims.unsupported("It's so hot today.", claims.Facts(temp_f=None)) != []   # no facts: no backing
    house = claims.Facts(house=["The kitchen display shows the photo clock.", "No music is playing."])
    assert claims.unsupported("The kitchen display is on the photo clock.", house) == []
    assert claims.unsupported("There's no music playing right now.", house) == []
    assert claims.unsupported("¿Quieres ver algo en la pantalla de la cocina?", house) == []
    assert "house" in [c.kind for c in claims.unsupported("The kitchen display just popped up a recipe.", house)]
    assert claims.unsupported("Hace tan poco calor afuera, con 55 grados y nublado.", DEC_1345) == []
    assert claims.unsupported("Since it's Tuesday, we could plan something for Saturday morning.", DEC_1345) == []
    assert claims.unsupported("Happy Tuesday morning!", DEC_1345)   # 1:45 PM
    wx = claims.Facts(now=DEC_1345.now, temp_f=56, sky="cloudy",
                      house=["Outside it's 56°F and cloudy, high 57, low 46."])
    for s in ["The forecast says highs around ninety.", "It feels like 80 out there.", "UV index is high.",
              "Mostly sunny today.", "It is breezy and drizzling.", "The humidity is brutal."]:
        assert claims.unsupported(s, wx), s
    for s in ["A high near 57 and cloudy, perfect for soup.", "Hace 56 grados afuera y está nublado.",
              "Let me check the weather for you."]:
        assert not claims.unsupported(s, wx), s


if __name__ == "__main__":
    test_finds_claims()
    test_not_claims()
    test_backed_by_facts()
    print("PASS")
