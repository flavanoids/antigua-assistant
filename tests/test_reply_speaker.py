#!/usr/bin/env python3
"""speech_stream.ReplySpeaker (2026-12-06): a streamed reply is voiced in order
while the model writes, the first sentence alone, a bare opener joined to the
next sentence, later sentences grouped so the speaker never runs dry.

Run: python3 tests/test_reply_speaker.py   (also works under pytest)
"""

import sys
import time
from pathlib import Path

import _isolated  # noqa: F401

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import speech_stream

_real_wav_seconds = speech_stream.wav_seconds


def teardown_function(_fn):
    speech_stream.wav_seconds = _real_wav_seconds


def _speaker(clip_s=3.0, synth_s=0.0):
    said = []

    def say(text, stage):
        time.sleep(synth_s)
        said.append((text, stage, time.monotonic()))
        return None if not text else "x.wav"

    sp = speech_stream.ReplySpeaker(say)
    speech_stream.wav_seconds = lambda p: clip_s
    return sp, said


def test_first_sentence_alone_then_grouped():
    sp, said = _speaker(clip_s=4.0)
    sp.add("The library closes at eight tonight, so there's time.")
    time.sleep(0.1)
    sp.add("It opens at nine tomorrow.")
    sp.add("Sunday it's closed all day.")
    sp.join()
    assert [s[0] for s in said] == [
        "The library closes at eight tonight, so there's time.",
        "It opens at nine tomorrow. Sunday it's closed all day."], said
    assert [s[1] for s in said] == ["tts_first", "tts_rest"]
    assert sp.stages.keys() == {"tts_first", "tts_rest"}


def test_rest_goes_before_the_audio_runs_out():
    """A short first clip: the next sentence goes at once, not at the end."""
    sp, said = _speaker(clip_s=0.3)
    sp.add("Here's one that's a little dramatic.")
    time.sleep(0.05)
    sp.add("The storm hit at midnight.")
    time.sleep(0.3)
    assert len(said) == 2, said              # sent while the model is still writing
    sp.add("The lights went out.")
    sp.join()
    assert len(said) == 3


def test_bare_opener_waits_for_the_next_sentence():
    sp, said = _speaker()
    sp.add("Sure.")
    time.sleep(0.2)
    assert said == []
    sp.add("Dear Lord, thank you for this moment.")
    sp.add("Amen.")
    sp.join()
    assert said[0][0] == "Sure. Dear Lord, thank you for this moment.", said


def test_bare_opener_alone_after_the_wait():
    sp, said = _speaker()
    t0 = time.monotonic()
    sp.add("Sure.")
    time.sleep(speech_stream.SHORT_FIRST_WAIT_S + 0.2)
    assert said and said[0][0] == "Sure."
    assert said[0][2] - t0 >= speech_stream.SHORT_FIRST_WAIT_S - 0.05
    sp.join()


def test_split_head_goes_first_alone():
    sp, said = _speaker()
    sp.add("Nothing's actually all that dramatic around here,")
    sp.add("but I can tell you about the storm.")
    sp.join()
    assert said[0][0] == "Nothing's actually all that dramatic around here,", said


def test_chunks_stay_under_the_cap():
    sp, said = _speaker(clip_s=30.0)
    sp.add("This first sentence starts the reply off properly.")
    for i in range(20):
        sp.add(f"Sentence number {i} has a few more words in it.")
    sp.join()
    assert all(len(s[0]) <= speech_stream.CHUNK_CHARS for s in said), said
    assert " ".join(s[0] for s in said).count("Sentence number") == 20


def test_stop_ends_it():
    stop = [False]
    said = []
    sp = speech_stream.ReplySpeaker(lambda text, stage: said.append(text) or "x.wav", stopped=lambda: stop[0])
    stop[0] = True
    sp.add("This should never be spoken by anyone at all.")
    sp.join()
    assert said == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
