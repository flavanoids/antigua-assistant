#!/usr/bin/env python3
"""The reply builders every skill shares (antigua_core/turn.py).

Checks what a skill's reply turns into: one synthesis for a short reply, a
chunked stream for a long one, Spanish on a Spanish turn, the flags the mic
and the server read (expects_reply, streaming, end_conversation), and that
the wake word stops a stream between chunks.

    python3 tests/test_turn.py      # also works under pytest
"""

import importlib
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "server"))
os.environ["ANTIGUA_CONFIG"] = str(REPO / "server" / "config" / "server.example.yaml")
importlib.import_module("_isolated")  # temp data dir; must precede antigua_core
turn = importlib.import_module("antigua_core.turn")
settings = importlib.import_module("antigua_core.settings")

LONG = (
    "First, whisk the eggs with the sugar until pale. Then fold in the flour "
    "a third at a time. Pour into the tin and level the top. Bake for forty "
    "minutes, until a skewer comes out clean. Let it cool before slicing."
)


class Recorder:
    """A backend that records what it was asked to say and where it played."""

    def __init__(self, spanish=None):
        self.said, self.played = [], []
        self.spanish = spanish

    def backend(self, static_dir=None):
        def synthesize(text, lang="en"):
            self.said.append((text, lang))
            return f"voice/reply{len(self.said)}.wav"

        return turn.Backend(
            transcribe=None,
            synthesize=synthesize,
            ask_llm_stream=None,
            audio_url_base=lambda: "http://antigua",
            memory_store=None,
            list_store=None,
            timers=None,
            weather_cache=None,
            news_cache=None,
            static_audio_dir=static_dir,
            translate_to_spanish=(lambda _text: self.spanish) if self.spanish else None,
        )


def setup(spanish=None, static_dir=None):
    rec = Recorder(spanish)
    turn.B = rec.backend(static_dir)
    turn.reply_observers[:] = []
    settings.mqtt_publish = lambda topic, payload: rec.played.append((topic, payload))
    return rec


def test_short_reply_is_one_synthesis():
    rec = setup()
    r = turn.speak(turn.Turn("what is 12 times 13", "c1", 0.4), "That's 156.", action="calc")
    assert rec.said == [("That's 156.", "en")]
    assert r["audio_file"] == "voice/reply1.wav"
    assert r["action"] == "calc"
    assert r["stt_time"] == 0.4
    assert r["conversation_id"] == "c1"
    assert "streaming" not in r
    assert rec.played == []


def test_long_reply_streams_in_chunks():
    rec = setup()
    r = turn.speak(turn.Turn("how do I bake it", "c1", 0), LONG)
    chunks = turn.speech_chunks(LONG)
    assert len(chunks) > 1
    assert " ".join(chunks) == LONG
    assert [text for text, _ in rec.said] == chunks
    assert len(rec.played) == len(chunks)
    assert all(t == "antigua/play" for t, _ in rec.played)
    assert r["streaming"] is True
    assert r["audio_file"] is None
    assert r["response"] == LONG


def test_quiet_turn_never_plays():
    rec = setup()
    r = turn.speak(turn.Turn("how do I bake it", "c1", 0, quiet=True), LONG)
    assert rec.played == []
    assert rec.said == [(LONG, "en")]
    assert "streaming" not in r


def test_spanish_turn_is_answered_in_spanish():
    rec = setup(spanish="Son ciento cincuenta y seis.")
    r = turn.speak(turn.Turn("cuánto es 12 por 13", "c1", 0, language="es"), "That's 156.")
    assert rec.said == [("Son ciento cincuenta y seis.", "es")]
    assert r["response"] == "Son ciento cincuenta y seis."


def test_say_lang_is_spoken_as_is():
    rec = setup(spanish="never used")
    turn.speak(turn.Turn("x", "c1", 0, language="es"), "Hola.", say_lang="es")
    assert rec.said == [("Hola.", "es")]


def test_ask_expects_a_reply():
    setup()
    r = turn.ask(turn.Turn("set a timer", "c1", 0), "For how long?", action="timer_ask")
    assert r["expects_reply"] is True
    assert r["action"] == "timer_ask"
    assert turn.asks("For how long?")
    assert not turn.asks("Done.")


def test_confirmed_without_a_jingle_keeps_the_speech():
    rec = setup()
    r = turn.speak_confirmed(turn.Turn("lights off", "c1", 0), "Done.")
    assert r["audio_file"] == "voice/reply1.wav"
    assert rec.said == [("Done.", "en")]


def test_dismiss_ends_the_conversation_silently():
    setup()
    r = turn.dismiss(turn.Turn("never mind", "c1", 0))
    assert r["end_conversation"] is True
    assert r["response"] == ""
    assert r["audio_file"] == ""


def test_resp_and_observers():
    setup()
    seen = []
    turn.reply_observers.append(lambda t, reply: seen.append((t.transcript, reply)))
    r = turn.resp(
        turn.Turn("who is that", "c1", 0),
        "That's Frida Kahlo.",
        "/x.wav",
        llm_time=1.5,
        cards=["person"],
    )
    assert seen == [("who is that", "That's Frida Kahlo.")]
    assert r["llm_time"] == 1.5
    assert r["cards"] == ["person"]
    assert "action" not in r


def test_stop_interrupts_a_stream_between_chunks():
    rec = setup()
    synth = turn.B.synthesize

    def stop_after_first(text, lang="en"):
        turn.request_stop()
        return synth(text, lang=lang)

    turn.B.synthesize = stop_after_first
    turn.publish_audio(turn.Turn("how do I bake it", "c1", 0), LONG)
    assert len(rec.said) == 1
    assert len(rec.played) == 1


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
