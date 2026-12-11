"""'Train my voice' recording sessions (voice_record.py)."""

import json
import sys
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

from antigua_core import voice_record as vr
from antigua_core import voice_script


def _wav(path, speech_amp=6000, room_amp=60, seconds=6.0, sr=16000):
    t = np.arange(int(sr * seconds)) / sr
    voice = (speech_amp * np.sin(2 * np.pi * 220 * t)) * (np.sin(2 * np.pi * 0.5 * t) > 0)
    a = voice + np.random.default_rng(0).normal(0, room_amp, t.size)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes(np.clip(a, -32767, 32767).astype(np.int16).tobytes())
    return str(path)


def _recorder(tmp_path, heard=lambda p: ""):
    sent, cards = [], []
    rec = vr.Recorder(tmp_path, publish=lambda t, p: sent.append((t, p)),
                      analyze=lambda p: {"speech_s": 3.0}, transcribe=lambda p, lang: heard(p),
                      show_card=cards.append, link=lambda tok: f"http://lan/rec/{tok}")
    return rec, sent, cards


def _post(rec, tok, action, body=None):
    code, _, out = rec.handle("POST", f"/rec/{tok}/{action}", json.dumps(body or {}).encode())
    return code, json.loads(out)


def _wait(rec, tok, status, limit=5.0):
    end = time.time() + limit
    while time.time() < end:
        st = json.loads(rec.handle("GET", f"/rec/{tok}/state", b"")[2])
        if st["status"] == status:
            return st
        time.sleep(0.02)
    raise AssertionError(f"never reached {status}: {st}")


def test_words_heard_counts_repeats_and_accents():
    assert vr.words_heard("Hola, ¿qué tal?", "hola que tal") == 1.0
    assert vr.words_heard("one two two", "one two") == 2 / 3
    assert vr.words_heard("", "anything") == 1.0


def test_levels_and_verdicts(tmp_path):
    p = voice_script.BY_ID["EN1"]
    good = vr.levels(_wav(tmp_path / "g.wav"))
    assert vr.verdict(p, good, 4.0, 0.9) == "ok"
    assert vr.verdict(p, good, 4.0, 0.3) == "words"
    assert vr.verdict(p, good, 0.5, None) == "nothing"
    assert vr.verdict(p, vr.levels(_wav(tmp_path / "q.wav", speech_amp=200, room_amp=5)), 4.0, 1) == "quiet"
    assert vr.verdict(p, vr.levels(_wav(tmp_path / "n.wav", room_amp=2500)), 4.0, 1) == "noisy"
    loud = vr.levels(_wav(tmp_path / "l.wav", speech_amp=40000))
    assert vr.verdict(p, loud, 4.0, 1) == "loud"
    assert vr.verdict(voice_script.BY_ID["EN_FREE"], good, 10.0, None) == "short"


def test_plan_languages():
    assert vr.voice_script.plan("en")[0] == "EN1" and len(voice_script.plan("both")) == 18
    assert all(i.startswith("ES") for i in voice_script.plan("es"))


def test_session_flow(tmp_path):
    script = voice_script.BY_ID["EN1"].text
    rec, sent, cards = _recorder(tmp_path, heard=lambda p: script)
    said = rec.begin("en", None)
    assert "QR" in said and "foot" in said
    assert cards[-1]["step"]["stage"] == "scan" and cards[-1]["step"]["qr"].startswith("http://lan/rec/")
    tok = rec.active().token
    # wrong token, then the page itself
    assert rec.handle("GET", "/rec/AAAAAAAAAAAA", b"")[0] == 410
    code, ctype, body = rec.handle("GET", f"/rec/{tok}", b"")
    assert code == 200 and ctype.startswith("text/html") and tok.encode() in body
    # no consent, no start
    assert _post(rec, tok, "begin", {"name": "Rosa", "langs": "en"})[0] == 409
    code, st = _post(rec, tok, "begin", {"name": "Rosa", "langs": "en", "consent": True})
    assert code == 200 and st["status"] == "ready" and st["total"] == 9
    assert cards[-1]["step"]["stage"] == "take" and "Rosa" in cards[-1]["step"]["prompt"]
    _, st = _post(rec, tok, "start")
    assert st["status"] == "recording"
    topic, msg = sent[-1]
    assert topic == vr.TAKE_TOPIC and msg["action"] == "start"
    _post(rec, tok, "stop")
    assert sent[-1][1] == {"action": "stop", "id": msg["id"]}
    assert not rec.take_arrived("wrong", _wav(tmp_path / "x.wav"))
    assert rec.take_arrived(msg["id"], _wav(tmp_path / "t.wav"))
    st = _wait(rec, tok, "checked")
    assert st["result"]["verdict"] == "ok" and st["next_tone"] == "Calm and reassuring"
    folder = Path(rec.active().dir)
    assert (folder / "EN1.wav").exists()
    meta = json.loads((folder / "session.json").read_text())
    assert meta["consent"]["by"] == "Rosa" and meta["takes"]["EN1"]["verdict"] == "ok"
    _, st = _post(rec, tok, "next")
    assert st["pos"] == 1 and st["status"] == "ready" and st["done"] == [0]
    _, st = _post(rec, tok, "finish")
    assert st["status"] == "done"
    _post(rec, tok, "close")
    assert rec.active() is None and cards[-1] is None


def test_overdue_take_and_busy(tmp_path):
    rec, sent, _ = _recorder(tmp_path)
    rec.begin("es", "Rosa")
    tok = rec.active().token
    _post(rec, tok, "begin", {"name": "Rosa", "langs": "es", "consent": True})
    _post(rec, tok, "start")
    assert "grabando" in rec.begin("es", None).lower()      # someone else asks mid-take
    _post(rec, tok, "stop")
    rec.active().stop_at -= vr.TAKE_WAIT_S + 1
    st = json.loads(rec.handle("GET", f"/rec/{tok}/state", b"")[2])
    assert st["status"] == "checked" and st["result"]["verdict"] == "no_clip"


def test_spanish_reply_and_new_session_replaces_idle_one(tmp_path):
    rec, _, _ = _recorder(tmp_path)
    assert "código QR" in rec.begin("es", None)
    first = rec.active().token
    rec.begin("en", None)
    assert rec.active().token != first
    assert rec.handle("GET", f"/rec/{first}/state", b"")[0] == 410


def test_fonts_served(tmp_path):
    rec, _, _ = _recorder(tmp_path)
    code, ctype, body = rec.handle("GET", "/rec/font/MonaSans.woff2", b"")
    assert code == 200 and ctype == "font/woff2" and body[:4] == b"wOF2"
    assert rec.handle("GET", "/rec/font/../../etc", b"")[0] == 404
