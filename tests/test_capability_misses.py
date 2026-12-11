#!/usr/bin/env python3
"""scripts/capability_misses.py: what it pulls out of server.log, and that
/pipeline_text probes (qa=1) don't count."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server" / "scripts"))
import capability_misses as cm

LOG = """\
10:00:00.000 [INFO] STT [0.40s]: Start playing music.
10:00:00.010 [INFO] Near miss: 'Start playing music.' -> 'play music' (music)
10:00:01.000 [INFO] TURN route=music total=1.00s first_audio=0.90s | stt=0.40
10:01:00.000 [INFO] STT [0.40s]: book a table for two
10:01:00.010 [INFO] Unsupported: 'book a table for two' -> "I can't do that."
10:01:00.500 [INFO] TURN route=unsupported total=0.50s first_audio=0.50s | stt=0.40
10:02:00.000 [INFO] STT [0.40s]: show me Hexed
10:02:01.000 [INFO] LLM stream [1.00s]: I can't show you the movie.
10:02:01.100 [INFO] TURN route=llm total=1.10s first_audio=1.10s | llm_first=1.00
10:03:00.000 [INFO] STT [0.00s]: can you see me
10:03:01.000 [INFO] LLM stream [1.00s]: No, I can't see you.
10:03:01.100 [INFO] TURN route=llm total=1.10s first_audio=1.10s | llm_first=1.00 qa=1
"""


def test_scan():
    found = cm.scan(LOG.splitlines())
    assert found["near_miss"] == ["'Start playing music.' -> 'play music' (music)"]
    assert found["unsupported"] == ["'book a table for two' -> \"I can't do that.\""]
    assert found["model_cant"] == ["'show me Hexed' -> \"I can't show you the movie.\""]   # the qa=1 probe is left out


if __name__ == "__main__":
    test_scan()
    print("ok")
