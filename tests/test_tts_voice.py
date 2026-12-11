#!/usr/bin/env python3
"""Tests for the Kokoro voice shaping: ellipses kept as hesitations, the
misaki pronunciation overrides, sentence splitting and the loudness/EQ polish.

No models: the TTS server module is imported but Kokoro is never loaded.

Run: python3 tests/test_tts_voice.py   (also works under pytest)
"""

import os
import sys
from pathlib import Path

import numpy as np

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import settings

settings.configure({})

import kokoro_tts_server_flask as tts
from antigua_core.tts_text import clean_for_tts


def test_ellipsis_survives_cleaning():
    assert clean_for_tts("Okay... done.") == "Okay… done."
    assert clean_for_tts("Hmm… let me check.") == "Hmm… let me check."
    assert clean_for_tts("See you then..") == "See you then."
    assert clean_for_tts("Bueno... ya está.", "es") == "Bueno… ya está."


def test_spoken_openers_survive_cleaning():
    # "Well," "So," "Right," stay since 2026-12-05 (user decision): how a person
    # eases into an answer. The assistant tics still go, and so does "Look,".
    assert clean_for_tts("Well, I think so.") == "Well, I think so."
    # No comma is added where the text has none (comma pauses removed 2026-12-06, user decision).
    assert clean_for_tts("Well I think so.") == "Well I think so."
    assert clean_for_tts("Right now it is sunny.") == "Right now it is sunny."
    assert clean_for_tts("So, here's the plan.") == "So, here's the plan."
    assert clean_for_tts("Right, ten minutes then.") == "Right, ten minutes then."
    assert clean_for_tts("Yeah, that works.") == "Yeah, that works."
    assert clean_for_tts("Uh, okay.") == "Uh, okay."
    assert clean_for_tts("Sure, here's the weather.") == "Here's the weather."
    assert clean_for_tts("Look, I couldn't find that.") == "I couldn't find that."
    assert clean_for_tts("Good question! Paris is the capital.") == "Paris is the capital."


def test_misaki_overrides_respellings():
    sub = lambda t: tts._MISAKI_SAY_RE.sub(lambda m: f"[{m.group(0)}]", t)
    assert sub("Good morning, No-ee.") == "Good morning, [No-ee]."
    assert sub("This is Antigwa.") == "This is [Antigwa]."
    assert sub("No-eel Antigwan") == "No-eel Antigwan"   # whole words only


def test_sentence_split():
    split = tts._SENTENCE_RE.split
    assert split("It's done! Want another? Okay.") == ["It's done!", "Want another?", "Okay."]
    assert split("Hmm… I'm not sure.") == ["Hmm…", "I'm not sure."]
    assert split("Seventy-two degrees.") == ["Seventy-two degrees."]


def test_polish_levels_and_keeps_length():
    t = np.arange(tts.SAMPLE_RATE) / tts.SAMPLE_RATE
    for amp in (0.02, 0.5):
        x = (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        y = tts._polish(x)
        assert len(y) == len(x) and y.dtype == np.float32
        assert abs(20 * np.log10(np.sqrt(np.mean(y ** 2))) - tts.TARGET_RMS_DB) < 0.1
    assert len(tts._polish(np.zeros(0, dtype=np.float32))) == 0


def test_polish_cuts_highs_not_lows():
    t = np.arange(tts.SAMPLE_RATE) / tts.SAMPLE_RATE
    lo, hi = np.sin(2 * np.pi * 300 * t), np.sin(2 * np.pi * 10000 * t)
    y = tts._polish((0.1 * (lo + hi)).astype(np.float32))
    spec = np.abs(np.fft.rfft(y))
    ratio_db = 20 * np.log10(spec[10000] / spec[300])   # 1 s → 1 Hz bins
    assert -3.5 < ratio_db < -2.0




# ── ZONOS3 front voice (2026-12-04) ──────────────────────────────────────────

def _wav_bytes(x, sr=44100):
    import io
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, x, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class _Resp:
    def __init__(self, data): self._d = data
    def read(self): return self._d
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_zonos_trims_lead_silence_and_matches_loudness(monkeypatch):
    import io
    monkeypatch.setattr(tts, "ZONOS_URL", "http://127.0.0.1:5510/v2/generate")
    import soundfile as sf
    sr = 44100
    tone = 0.9 * np.sin(np.linspace(0, 2000, sr)).astype(np.float32)
    x = np.concatenate([np.zeros(int(0.4 * sr), np.float32), tone, np.zeros(int(0.4 * sr), np.float32)])
    monkeypatch.setattr(tts.urllib.request, "urlopen", lambda req, timeout: _Resp(_wav_bytes(x, sr)))
    y, _ = sf.read(io.BytesIO(tts._zonos("Hi.", "en")), dtype="float32")
    assert abs(len(y) / sr - (1.0 + 0.04 + 0.10)) < 0.01        # 0.4 s lead/tail -> 0.04 / 0.10
    assert np.abs(y).max() <= 0.951
    rms_db = 20 * np.log10(np.sqrt(np.mean(y ** 2)))
    assert rms_db <= tts.ZONOS_RMS_DBFS + 0.5


def test_zonos_failure_or_silence_falls_back(monkeypatch):
    monkeypatch.setattr(tts, "ZONOS_URL", "http://127.0.0.1:5510/v2/generate")
    def boom(req, timeout): raise OSError("connection refused")
    monkeypatch.setattr(tts.urllib.request, "urlopen", boom)
    assert tts._zonos("Hi.", "en") is None
    monkeypatch.setattr(tts.urllib.request, "urlopen",
                        lambda req, timeout: _Resp(_wav_bytes(np.zeros(4410, np.float32))))
    assert tts._zonos("Hi.", "en") is None


def test_zonos_off_without_dropin():
    # The backup gets this file but no ZONOS_* env: Kokoro only.
    assert not tts.ZONOS_ON or os.environ.get("ZONOS_URL")


def test_short_replies_take_the_checked_path(monkeypatch):
    # ZONOS3 babbles after texts under 5 words: those go through _zonos_short
    # (checked takes) and never straight to _zonos; Kokoro if the check fails.
    calls, short = [], []
    monkeypatch.setattr(tts, "ZONOS_ON", True)
    monkeypatch.setattr(tts._HOUSE, "emb", {"en": "x", "es": "x"})
    monkeypatch.setattr(tts, "_zonos", lambda text, lang, seed=None, max_frames=None, v=None: calls.append(text) or b"RIFF")
    monkeypatch.setattr(tts, "_zonos_short", lambda text, lang, v=None: short.append(text) or None)
    class _Stop(Exception):
        pass
    def no_kokoro(): raise _Stop()
    monkeypatch.setattr(tts, "get_model", no_kokoro)
    client = tts.app.test_client()
    for text in ("Done.", "Sure thing.", "Sorry, I missed that."):
        try:
            client.post("/tts", json={"text": text, "lang": "en"})
        except _Stop:
            pass
    assert calls == [] and short == ["Done.", "Sure thing.", "Sorry, I missed that."]
    assert client.post("/tts", json={"text": "Your kitchen timer is done.", "lang": "en"}).data == b"RIFF"
    assert calls == ["Your kitchen timer is done."]


def test_zonos_short_retries_cuts_and_caches(monkeypatch, tmp_path):
    import io
    import soundfile as sf
    sr = 44100
    monkeypatch.setattr(tts, "ZONOS_SHORT_DIR", tmp_path)
    takes = []
    def fake_zonos(text, lang, seed=None, max_frames=None, v=None):
        takes.append(seed)
        return _wav_bytes(0.3 * np.sin(np.linspace(0, 3000, 2 * sr)).astype(np.float32), sr)
    monkeypatch.setattr(tts, "_zonos", fake_zonos)
    class W:
        def __init__(self, word, end): self.word, self.end = word, end
    class Seg:
        def __init__(self, words): self.words = words
    heard = iter([[W(" I", 0.2), W(" got", 0.4), W(" it.", 0.6)],                  # wrong words: retry
                  [W(" Got", 0.2), W(" it.", 0.5), W(" I", 0.9), W(" think", 1.3)],   # right, then babble: cut
                  [W(" Listo.", 0.4), W(" Y", 0.8)]])                                  # Spanish, heard in Spanish
    langs = []
    class Asr:
        def transcribe(self, x, **kw):
            langs.append(kw["language"])
            return iter([Seg(next(heard))]), None
    monkeypatch.setattr(tts, "_asr", Asr())
    out = tts._zonos_short("Got it.", "en")
    y, _ = sf.read(io.BytesIO(out), dtype="float32")
    assert len(takes) == 2 and takes[0] != takes[1]
    assert abs(len(y) / sr - 0.70) < 0.01                  # cut 0.20 s after the last word
    assert tts._zonos_short("Got it.", "en") == out and len(takes) == 2   # cached: no new takes
    es = tts._zonos_short("Listo.", "es")
    assert abs(len(sf.read(io.BytesIO(es))[0]) / sr - 0.60) < 0.01 and langs[-1] == "es"
    assert tts._zonos_short("Ciao.", "it") is None


def test_words_match_spoken_forms():
    assert tts._canon("Alarm set for seven.") == tts._canon("Alarm set for 7")
    assert tts._canon("It's eight twenty-six PM.") == tts._canon("It's 8:26 p.m.")
    assert tts._canon("It's two oh five.") == tts._canon("It's 2:05.")
    assert tts._canon("Timer canceled.") == tts._canon("Timer cancelled.")
    assert tts._canon("Okay.") == tts._canon("OK")
    assert tts._canon("It's eight twenty-six PM.") == tts._canon("It's 826pm")
    assert tts._canon("It's twelve fifteen.") == tts._canon("It's 1215.")
    assert tts._canon("Oh no, sorry.") != tts._canon("No, sorry.")
    assert tts._canon("Got it.") != tts._canon("Got it. I think")


def test_match_tilt_evens_out_takes():
    sr = 44100
    t = np.arange(int(1.5 * sr)) / sr
    # a 120 Hz "vowel": harmonics up to 4 kHz, one take dull and one bright
    def take(bright):
        h = sum((bright if k * 120 > 1500 else 1.0) / k * np.sin(2 * np.pi * k * 120 * t) for k in range(1, 34))
        return (0.1 * h / np.abs(h).max()).astype(np.float32)
    dull, crisp = take(0.7), take(1.4)
    a, b = tts._vowel_tilt_db(dull, sr), tts._vowel_tilt_db(crisp, sr)
    assert b - a > 4
    target = (a + b) / 2
    for x in (dull, crisp):
        y = tts._match_tilt(x, sr, target)
        assert len(y) == len(x)
        assert abs(tts._vowel_tilt_db(y, sr) - target) < 0.3 * (b - a) / 2   # most of the gap closed
    assert tts._vowel_tilt_db(np.zeros(sr, np.float32), sr) is None
    assert tts._match_tilt(np.zeros(100, np.float32), sr, target).shape == (100,)


def test_english_takes_ask_for_steady_conditions(monkeypatch):
    import json
    monkeypatch.setattr(tts, "ZONOS_URL", "http://127.0.0.1:5510/v2/generate")
    sent = {}
    def fake(req, timeout):
        sent.update(json.loads(req.data))
        return _Resp(_wav_bytes(0.5 * np.sin(np.linspace(0, 2000, 44100)).astype(np.float32), 44100))
    monkeypatch.setattr(tts.urllib.request, "urlopen", fake)
    tts._zonos("Hello there, how are you today?", "en")
    assert sent["condition_values"] == {"fmax": 20000, "loudness": -19}
    sent.clear()
    monkeypatch.setitem(tts._HOUSE.conditions, "es", None)
    monkeypatch.delitem(tts._HOUSE.conditions, "es")
    tts._zonos("Hola, ¿cómo estás el día de hoy?", "es")
    assert "condition_values" not in sent   # a language without conditions sends none


def test_spanish_words_match_spoken_forms():
    c = tts._canon
    assert c("Son las seis y diez.") == c("Son las 6:10.")
    assert c("Treinta y cinco grados") == c("35 grados")
    assert c("Setenta por ciento") == c("70%")
    assert c("Buenos días") == c("buenos dias")
    assert c("Las seis y media") == c("Las 6:30")
    assert c("Listo.") != c("Listo. Y luego")


def test_heard_as_allows_a_misheard_sound_not_babble():
    c, h = tts._canon, tts._heard_as
    assert h(c("Me llaman antiva."), c("Me llaman Antigua."))          # tiny Whisper on the name
    assert h(c("Me llaman antiguas."), c("Me llaman Antigua."))
    assert not h(c("Me llaman Antigua. Así que"), c("Me llaman Antigua."))
    assert not h(c("Got it, I"), c("Got it."))                          # short replies: exact only
    assert not h(c("Bye now."), c("Got it."))
    assert h(c("Got it."), c("Got it."))


def test_heard_reply_tolerates_a_leading_hesitation():
    # "Uh, yeah, sure.": tiny Whisper may drop the "uh" or write it as another
    # sound, and a take without it is still the reply (not babble, not a skip).
    c, r = tts._canon, tts._heard_reply
    want, bare = c("Uh, yeah, sure."), c("Yeah, sure.")
    assert r(" Yeah, sure.", want, bare)             # Whisper dropped the "uh"
    assert r(" Uh, yeah, sure.", want, bare)        # ...or heard it
    assert r(" Huh, yeah, sure.", want, bare)       # ...or wrote it as another sound
    assert r(" Yeah, sure.", bare, bare)             # a reply without one, as before
    assert r(" No, listo.", c("Eh, no, listo."), c("No, listo."))   # Spanish too
    assert not r(" Yeah, sure.", want, want)        # want_bare == want: no second chance
    assert not r(" Sure.", want, bare)               # a real word missing is still a miss
    assert not r(" Yeah, sure, and I think.", want, bare)   # babble after it still fails
    assert not r(" Yeah sure.", c("Okay, yeah, sure."), c("Okay, yeah, sure."))   # a word isn't a hesitation
    assert tts._HESITATION_RE.sub("", "Umbrellas, uh, fine.") == "Umbrellas, uh, fine."   # whole words, leading only


def test_zonos_short_accepts_a_dropped_hesitation(monkeypatch, tmp_path):
    import io
    import soundfile as sf
    sr = 44100
    monkeypatch.setattr(tts, "ZONOS_SHORT_DIR", tmp_path)
    takes = []
    def fake_zonos(text, lang, seed=None, max_frames=None, v=None):
        takes.append(text)
        return _wav_bytes(0.3 * np.sin(np.linspace(0, 3000, 2 * sr)).astype(np.float32), sr)
    monkeypatch.setattr(tts, "_zonos", fake_zonos)
    class W:
        def __init__(self, word, end): self.word, self.end = word, end
    class Seg:
        def __init__(self, words): self.words = words
    class Asr:
        def transcribe(self, x, **kw): return iter([Seg([W(" Yeah", 0.3), W(" sure.", 0.6)])]), None
    monkeypatch.setattr(tts, "_asr", Asr())
    out = tts._zonos_short("Uh, yeah, sure.", "en")   # the "uh" wasn't heard: still the reply, one take
    assert out and takes == ["Uh, yeah, sure."]
    y, _ = sf.read(io.BytesIO(out), dtype="float32")
    assert abs(len(y) / sr - 0.80) < 0.01             # cut 0.20 s after the last word
    assert tts._zonos_short("Uh, yeah, sure.", "en") == out and len(takes) == 1   # cached


# ── Voice packs: a voice per request (2026-12-05, Phase 1) ───────────────────

def _second_voice(tmp_path, **sound):
    from antigua_core import voices
    emb = tmp_path / "second.npy"
    emb.write_bytes(b"\x01" * 16)
    pack = voices.VoicePack(id="second", name="Second", consent={"by": "t", "date": "2026-12-05"},
                            sound={"en": voices.Sound(str(emb), {"expressive.expressive": 1}, **sound)},
                            kokoro={"en": {"af_heart": 1.0}})
    return tts._pack_voice(pack, tts._HOUSE).load(), emb


def test_a_second_voice_sends_its_own_sound(monkeypatch, tmp_path):
    import base64
    import json
    v, emb = _second_voice(tmp_path)
    house_es = tts._HOUSE.controls["es"]
    assert v.emb["en"] == v.emb["es"] == base64.b64encode(emb.read_bytes()).decode()   # English-only: Spanish too
    assert v.controls["en"] == {"expressive.expressive": 1} and v.controls["es"] == house_es
    assert v.tilt == tts._HOUSE.tilt and v.conditions == tts._HOUSE.conditions        # unset: the house voice's
    monkeypatch.setattr(tts, "ZONOS_URL", "http://127.0.0.1:5510/v2/generate")
    sent = []
    monkeypatch.setattr(tts.urllib.request, "urlopen", lambda req, timeout: sent.append(json.loads(req.data)) or _Resp(
        _wav_bytes(0.5 * np.sin(np.linspace(0, 2000, 44100)).astype(np.float32), 44100)))
    tts._zonos("Hello there, how are you today?", "en", v=v)
    assert sent[0]["speaker_embedding_base64"] == v.emb["en"] and sent[0]["controls"] == {"expressive.expressive": 1}


def test_short_reply_cache_is_per_voice(monkeypatch, tmp_path):
    v, _ = _second_voice(tmp_path)
    monkeypatch.setattr(tts, "ZONOS_SHORT_DIR", tmp_path)
    keys = []
    real_exists = tts.Path.exists
    monkeypatch.setattr(tts, "_get_asr", lambda: False)   # no checker: returns None after keying
    monkeypatch.setattr(tts.Path, "exists", lambda p: keys.append(p.name) or real_exists(p))
    tts._zonos_short("Got it.", "en")
    tts._zonos_short("Got it.", "en", v)
    assert len(keys) == 2 and keys[0] != keys[1]


def test_request_picks_the_voice_unknown_is_the_house(monkeypatch, tmp_path):
    v, _ = _second_voice(tmp_path)
    monkeypatch.setitem(tts.VOICES, "second", v)
    monkeypatch.setattr(tts, "ZONOS_ON", True)
    monkeypatch.setattr(tts._HOUSE, "emb", {"en": "x", "es": "x"})
    used = []
    monkeypatch.setattr(tts, "_zonos", lambda text, lang, seed=None, max_frames=None, v=None: used.append(v.id) or b"RIFF")
    client = tts.app.test_client()
    line = "This line is long enough for the plain path."
    assert client.post("/tts", json={"text": line, "voice": "second"}).headers["X-Voice"] == "second"
    assert client.post("/tts", json={"text": line, "voice": "nobody"}).headers["X-Voice"] == tts._HOUSE.id
    assert client.post("/tts", json={"text": line}).headers["X-Voice"] == tts._HOUSE.id
    assert used == ["second", tts._HOUSE.id, tts._HOUSE.id]
    assert set(client.get("/health").json["voices"]) >= {"second", tts._HOUSE.id}


def test_kokoro_blend_per_voice(monkeypatch, tmp_path):
    v, _ = _second_voice(tmp_path)
    monkeypatch.setitem(tts._voices, "en", "HOUSE_EN")
    monkeypatch.setitem(tts._voices, "es", "HOUSE_ES")
    monkeypatch.setattr(tts._HOUSE, "blends", {})
    class K:
        def get_voice_style(self, name): return np.full(3, 2.0) if name == "af_heart" else np.zeros(3)
    monkeypatch.setattr(tts, "kokoro", K())
    monkeypatch.setattr(tts, "_styles", {})
    assert tts._kokoro_style(tts._HOUSE, "en") == "HOUSE_EN"     # no blend of its own: BLENDS
    assert np.allclose(tts._kokoro_style(v, "en"), 2.0)           # its own blend
    assert tts._kokoro_style(v, "es") == "HOUSE_ES"               # no Spanish blend: the house's


def test_tone_lays_its_controls_over_the_voice(monkeypatch, tmp_path):
    v, _ = _second_voice(tmp_path)
    v.tones = {"alert": {"expressive.expressive": 2, "pitch.pitch_range": 0}}
    a = tts._with_tone(v, "alert")
    assert a.controls["en"] == {"expressive.expressive": 2, "pitch.pitch_range": 0}
    assert v.controls["en"] == {"expressive.expressive": 1}, "the voice itself is untouched"
    assert a.emb is v.emb and tts._with_tone(v, "alert") is a
    assert tts._with_tone(v, "chat") is v and tts._with_tone(v, None) is v   # not tuned: as it is
    monkeypatch.setitem(tts.VOICES, "second", v)
    monkeypatch.setattr(tts, "ZONOS_ON", True)
    used = []
    monkeypatch.setattr(tts, "_zonos", lambda text, lang, seed=None, max_frames=None, v=None, spans=None:
                        used.append(v.controls["en"]) or b"RIFF")
    client = tts.app.test_client()
    line = "This line is long enough for the plain path."
    client.post("/tts", json={"text": line, "voice": "second", "tone": "alert"})
    client.post("/tts", json={"text": line, "voice": "second", "tone": "chat"})
    assert used == [a.controls["en"], v.controls["en"]]


def test_tone_can_differ_per_language(monkeypatch, tmp_path):
    v, _ = _second_voice(tmp_path)
    v.controls = {"en": {"expressive.expressive": 1}, "es": {"expressive.expressive": 2}}
    v.tones = {"chat": {"en": {"mood.valence": 1, "pitch.pitch": -0.5}, "es": {"mood.valence": 0.5}}}
    monkeypatch.setattr(tts, "_toned", {})
    c = tts._with_tone(v, "chat")
    assert c.controls["en"] == {"expressive.expressive": 1, "mood.valence": 1, "pitch.pitch": -0.5}
    assert c.controls["es"] == {"expressive.expressive": 2, "mood.valence": 0.5}

def test_long_pauses_are_cut_down():
    sr = 1000
    tone = 0.5 * np.sin(np.linspace(0, 300, 300)).astype(np.float32)
    x = np.concatenate([tone, np.zeros(1200, np.float32), tone, np.zeros(400, np.float32), tone])
    y = tts._cap_pauses(x, sr, float(np.abs(x).max()))
    assert len(y) == len(x) - (1200 - int(tts.ZONOS_KEEP_PAUSE_S * sr)), "only the long gap shrinks"
    assert np.allclose(y[-700:], x[-700:]), "a natural pause is left alone"
    assert len(tts._cap_pauses(tone, sr, 0.5)) == len(tone)


def test_only_yes_no_questions_get_the_rise():
    rise = tts._rising_question
    assert rise("Do you want me to set a timer?", "en")
    assert rise("Oh, that's great! So, are the dogs coming with you?", "en")
    assert rise("You want the big one?", "en"), "a statement said as a question rises too"
    assert not rise("What are you going to cook first?", "en"), "wh-questions fall in speech"
    assert not rise("Okay, how was the drive?", "en")
    assert not rise("Are you there? I think so.", "en"), "only a take that ends on the question"
    assert not rise("Bring a coat.", "en")
    assert rise("¿Quieres que ponga un temporizador?", "es")
    assert not rise("¡Qué bien! ¿Y qué vas a cocinar primero?", "es")
    assert not rise("Do you?", "fr")


def test_rise_span_covers_the_last_words():
    text = "Do you want me to set a timer?"
    (span,) = tts._rise_spans(text)
    assert text[span["start"]:span["end"]] == "a timer"
    assert span["controls"] == tts.QUESTION_RISE


def test_question_keeps_the_take_that_rises(monkeypatch):
    import io
    import soundfile as sf
    sr = 24000

    def take(end_hz):
        t = np.arange(int(1.6 * sr)) / sr
        f = np.where(t < 1.2, 200.0, end_hz)
        x = 0.3 * np.sin(2 * np.pi * np.cumsum(f) / sr).astype(np.float32)
        buf = io.BytesIO()
        sf.write(buf, x, sr, format="WAV", subtype="PCM_16")
        return buf.getvalue()
    falling, rising = take(170.0), take(240.0)
    seen = []

    def fake(text, lang, seed=None, max_frames=None, v=None, spans=None):
        seen.append((seed, spans))
        return falling if seed == tts.ZONOS_SEED else rising
    monkeypatch.setattr(tts, "_zonos", fake)
    assert tts._zonos_question("Do you want a timer?", "en", tts._HOUSE) == rising
    assert sorted(s for s, _ in seen) == [tts.ZONOS_SEED, tts.ZONOS_SEED + 1], "a rising take: no second pair"
    assert all(sp == tts._rise_spans("Do you want a timer?") for _, sp in seen)
    seen.clear()
    monkeypatch.setattr(tts, "_zonos", lambda text, lang, seed=None, max_frames=None, v=None, spans=None:
                        seen.append((seed, spans)) or (rising if seed == tts.ZONOS_SEED + 3 else falling))
    assert tts._zonos_question("Do you want a timer?", "en", tts._HOUSE) == rising
    assert sorted(s for s, _ in seen) == [tts.ZONOS_SEED + i for i in range(4)], "both fell: one more pair"


if __name__ == "__main__":
    # Under pytest itself: most tests need its monkeypatch/tmp_path, and a loop
    # placed above them (as this was until 2026-12-05) silently skipped them all.
    import pytest
    sys.exit(pytest.main([__file__, "-q", "--noconftest", "-p", "no:cacheprovider"]))
