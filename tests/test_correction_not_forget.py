""""That's wrong" corrects an answer; it forgets a memory only right after a save."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from antigua_core.intents.memory import is_correction_only, is_forget_request


def test_correction_only():
    assert is_correction_only("that's wrong, it was Tuesday not Monday")
    assert is_correction_only("That is wrong")
    assert not is_correction_only("forget that")
    assert not is_correction_only("that's wrong, delete the last one")
    assert is_forget_request("that's wrong")
