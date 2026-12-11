#!/usr/bin/env python3
"""Guided voice training (antigua_core.voice_training), driven end to end
with fake recordings: name, language, three spots, the summary, then keep
training, who am I, rename and remove.

Run: python3 tests/test_voice_training.py   (also works under pytest)
"""

import importlib
import random
import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401 — temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import voice_training as vt
from antigua_core.speaker_id import SpeakerProfiles

voice_training_skill = importlib.import_module("antigua_core.skills.voice_training")
conversation_state = importlib.import_module("antigua_core.conversation_state")


def _voice(seed, n=192):
    r = random.Random(seed)
    return [r.gauss(0, 1) for _ in range(n)]


class FakeMic:
    """analyze() for the trainer: whoever is 'speaking' now."""

    def __init__(self):
        self.base = _voice(1)
        self.speech = 0.8
        self.r = random.Random(7)

    def __call__(self, wav):
        return {"speech_s": self.speech,
                "embedding": [x + self.r.gauss(0, 0.3) for x in self.base]}


def make(tmp):
    wav = tmp / "clip.wav"
    wav.write_bytes(b"RIFF....WAVE")
    profiles = SpeakerProfiles(path=tmp / "speaker_profiles.json", min_similarity=0.35, min_margin=0.1)
    mic = FakeMic()
    tr = vt.Trainer(profiles, mic, tmp, household_member=lambda n: n if n == "Jordan" else None)
    return tr, profiles, mic, str(wav)


def run_captures(tr, wav, conv, r, woke=lambda i: True, limit=40):
    """Answer each capture with a clip and each 'ready' with 'ready'."""
    i = 0
    while not r.end and i < limit:
        if r.capture:
            r = tr.capture_turn(conv, r.capture["step"], wav, woke(i))
            i += 1
        elif r.expects:
            r = tr.text_turn("ready", conv, None)
        else:
            break
    return r, i


def test_full_session_and_commands():
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    tr, profiles, mic, wav = make(tmp)
    assert tr.handles("Improve voice recognition.", "c1")
    r = tr.text_turn("Improve voice recognition.", "c1", None)
    assert r.expects and "what's your name" in r.say.lower()
    assert r.card["kind"] == "voice_training"
    r = tr.text_turn("My name is jordan.", "c1", None)
    assert "Jordan" in r.say and r.expects
    r = tr.text_turn("Yes.", "c1", None)
    assert "English, Spanish, or both" in r.say
    r = tr.text_turn("Both, please.", "c1", None)
    assert r.capture and r.capture["kind"] == "wake" and r.say.endswith(vt.COUNTDOWN)
    assert "arm's length" in r.say
    # 9 wakes + 4 sentences; the 3rd wake across the room isn't heard.
    r, n = run_captures(tr, wav, "c1", r, woke=lambda i: i != 11)
    assert r.end and n == 13, (n, r.say)
    assert "All done, Jordan" in r.say and "2 of 3 from across the room" in r.say, r.say
    assert "speak a little louder" in r.say
    assert r.card["step"]["stage"] == "done"
    p = profiles.person("Jordan")
    assert p["member"] == "Jordan" and p["language"] == "both" and p["clips"] == 13
    assert p["wake"] == {"near": [3, 3], "mid": [3, 3], "far": [2, 3]}
    assert len(list((tmp / "voice_profiles" / p["id"]).glob("*.wav"))) == 13
    # The profile recognises a fresh clip of the same voice.
    match = profiles.identify(mic(wav)["embedding"])
    assert match and match[0] == "Jordan", match

    # Who am I / list.
    assert tr.text_turn("Who am I?", "c2", "Jordan").say == "You sound like Jordan."
    assert "not sure" in tr.text_turn("who am i", "c3", None).say
    assert "Jordan" in tr.text_turn("Whose voices do you know?", "c4", None).say

    # Keep training: weakest spot (across the room) first, added to the profile.
    r = tr.text_turn("Keep improving my voice recognition", "c5", "Jordan")
    assert "Jordan, right" in r.say
    r = tr.text_turn("yes", "c5", "Jordan")
    assert r.expects and "other side of the room" in r.say, r.say   # moves to the far spot first
    r, n = run_captures(tr, wav, "c5", r)
    assert r.end and "profile is updated" in r.say and n == 9, (n, r.say)
    p = profiles.person("Jordan")
    assert p["clips"] == 22 and p["wake"]["far"] == [4, 5]

    # Rename: only your own; the household link stays.
    r = tr.text_turn("Change my voice name to Jo", "c6", "Jordan")
    assert "I'll call you Jo instead of Jordan" in r.say
    r = tr.text_turn("yes", "c6", "Jordan")
    assert "call you Jo" in r.say
    assert profiles.person("Jo")["member"] == "Jordan" and profiles.person("Jordan") is None

    # Remove: someone else's is refused; your own after a yes.
    assert tr.text_turn("Remove Jo's voice", "c7", "Riley").say == "Only Jo can remove their own voice."
    assert "can't tell who's talking" in tr.text_turn("remove my voice", "c8", None).say
    r = tr.text_turn("Delete my voice", "c9", "Jo")
    assert "Are you sure" in r.say
    folder = tmp / "voice_profiles" / profiles.person("Jo")["id"]
    r = tr.text_turn("yes", "c9", "Jo")
    assert "removed Jo' voice" not in r.say and "removed Jo's voice" in r.say
    assert profiles.person("Jo") is None and not folder.exists()



def test_removing_your_voice_removes_its_clone():
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    tr, profiles, mic, wav = make(tmp)
    profiles.enroll("Ana", [mic(wav)["embedding"]])
    forgot = []
    tr.cloned, tr.forget_clone = (lambda n: n == "Ana"), forgot.append
    r = tr.text_turn("remove my voice", "r1", "Ana")
    assert "the copy of your voice I speak with" in r.say
    r = tr.text_turn("no", "r1", "Ana")
    assert forgot == [] and profiles.person("Ana") is not None
    tr.text_turn("remove my voice", "r2", "Ana")
    r = tr.text_turn("yes", "r2", "Ana")
    assert forgot == ["Ana"] and "won't speak in it" in r.say and profiles.person("Ana") is None

def test_retry_skip_stop_and_resume():
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    tr, profiles, mic, wav = make(tmp)
    tr.text_turn("learn to recognize me", "c1", None)
    tr.text_turn("I'm Alex", "c1", None)
    tr.text_turn("yeah", "c1", None)
    r = tr.text_turn("English", "c1", None)
    # Silence: retried twice, then skipped.
    mic.speech = 0.0
    r = tr.capture_turn("c1", r.capture["step"], wav, False)
    assert "didn't catch that" in r.say and "try again" in r.say
    first = r.capture["step"]
    r = tr.capture_turn("c1", r.capture["step"], wav, False)
    assert r.capture["step"] == first
    r = tr.capture_turn("c1", r.capture["step"], wav, False)
    assert "skip that one" in r.say and r.capture["step"] != first
    mic.speech = 0.8
    # Another known voice, once the session has three clips.
    profiles.enroll("Sam", [_voice(99)])
    for _ in range(3):
        r = tr.capture_turn("c1", r.capture["step"], wav, True)
    mic.base, keep = _voice(99), mic.base
    r = tr.capture_turn("c1", r.capture["step"], wav, True)
    assert "someone else" in r.say
    mic.base = keep
    # Stray capture ids are ignored.
    assert tr.capture_turn("c1", "nope", wav, True).end
    # Finish the first spot, walk to the second, then the window runs out.
    while r.capture:
        r = tr.capture_turn("c1", r.capture["step"], wav, True)
    assert r.expects and "10 feet" in r.say
    # A new wake later: a bare "ready" picks it up.
    assert tr.handles("ready", "c2")
    r = tr.text_turn("I'm ready", "c2", None)
    assert "pick up where we left off" in r.say and r.capture
    # Stop part way: keep what's done.
    r = tr.text_turn("stop", "c2", None)
    assert "keep what we've done" in r.say
    r = tr.text_turn("yes", "c2", None)
    assert r.end and "That's enough for now, Alex" in r.say
    assert profiles.person("Alex")["clips"] >= 3


def test_existing_profile_replace_and_names():
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    tr, profiles, mic, wav = make(tmp)
    profiles.enroll("Jordan", [_voice(5)])   # an old, noisy enrollment
    tr.text_turn("improve voice recognition", "c1", None)   # not recognised as her
    tr.text_turn("jordan", "c1", None)
    r = tr.text_turn("yes", "c1", None)
    assert "already have a voice saved for Jordan" in r.say
    r = tr.text_turn("yes", "c1", None)
    assert "English, Spanish, or both" in r.say
    r = tr.text_turn("spanish", "c1", None)
    r, n = run_captures(tr, wav, "c1", r)
    assert r.end and n == 13
    assert profiles.person("Jordan")["language"] == "es"
    assert profiles.identify(mic(wav)["embedding"])[0] == "Jordan"
    # Already known and recognised: improve or start over.
    r = tr.text_turn("improve voice recognition", "c2", "Jordan")
    assert "Want to improve it, or start over" in r.say
    r = tr.text_turn("stop", "c2", "Jordan")
    assert r.end and "Nothing was saved" in r.say
    assert vt.parse_name("Um, my name is Ana Maria.") == "Ana Maria"
    assert vt.parse_name("yes") is None and vt.parse_name("I think it is four words long") is None
    assert vt.parse_language("English and Spanish") == "both"
    assert vt.parse_language("español") == "es"
    assert not tr.handles("what's the weather", "c9")


def test_admin_removal_reaches_a_running_server():
    """enroll_speaker.py remove edits the file; the server's copy must notice,
    or its next save puts the profile back."""
    import os
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    path = tmp / "speaker_profiles.json"
    server = SpeakerProfiles(path=path)
    server.save_person("Alex", _voice(1), {"id": "abc"})
    server.save_person("Sam", _voice(2), {"id": "def"})
    admin = SpeakerProfiles(path=path)
    assert admin.remove("Alex")["id"] == "abc"
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 1))   # coarse-mtime filesystems
    assert server.enrolled_people() == ["Sam"]
    server.rename("Sam", "Sammy")
    assert SpeakerProfiles(path=path).enrolled_people() == ["Sammy"]


def test_through_the_pipeline():
    """The real turn path: "train my voice" by text, then a capture turn
    (no STT), whose audio is the instruction + countdown + beep in one WAV."""
    import numpy as np
    try:
        import soundfile as sf
    except ImportError:          # CI's 3.11 job has no audio packages
        print("test_through_the_pipeline: skipped, no soundfile")
        return
    sys.path.insert(0, str(Path(__file__).parent))
    from antigua_core import pipeline, settings
    from test_pipeline import make_backend
    settings.configure({"household": [{"name": "Alex"}]})
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    tr, profiles, mic, wav = make(tmp)
    be = make_backend("")
    def synth(text, lang="en"):
        p = tmp / f"tts_{abs(hash((text, lang)))}.wav"
        sf.write(str(p), np.zeros(2400, dtype=np.int16), 24000, subtype="PCM_16")
        return str(p)
    be.synthesize = synth
    be.voice_trainer = tr
    be.static_audio_dir = Path(__file__).parent.parent / "server" / "static_audio"
    pipeline.init(be)
    r = pipeline.dispatch_text("improve voice recognition", conversation_id="cv", quiet=True)
    assert r["action"] == "voice_training" and r["expects_reply"] and r["voice_train"]
    assert r.get("answer_window_s") == vt.ANSWER_WINDOW_S
    pipeline.dispatch_text("Alex", conversation_id="cv", quiet=True)
    pipeline.dispatch_text("yes", conversation_id="cv", quiet=True)
    r = pipeline.dispatch_text("English", conversation_id="cv", quiet=True)
    cap = r["voice_capture"]
    assert cap["kind"] == "wake" and cap["end_cue"].endswith("/audio/voice_done.wav")
    data, sr = sf.read(r["audio_file"], dtype="int16")
    assert len(data) > 2 * 2400 * sr // 24000   # speech, pause, beep
    r = voice_training_skill.run_capture(wav, "cv", cap["step"], woke=True)
    assert r["voice_capture"]["step"] != cap["step"] and r["action"] == "voice_training"
    # A Spanish session: the trainer's Spanish is spoken as is (never sent to
    # the translator), Spanish TTS, and the sentence countdown is Spanish.
    tr.text_turn("stop", "cv", None)
    calls = []
    be.translate_to_spanish = lambda text: calls.append(text) or "TRADUCIDO"
    be.translate_to_english = lambda text: {"Aprende a reconocer mi voz.": "Learn to recognize my voice.",
                                            "Me llamo Rosa.": "My name is Rosa."}.get(text, text)
    spoken = []
    be.synthesize = lambda text, lang="en": spoken.append((lang, text)) or synth(text, lang)
    r = pipeline.dispatch_text("Aprende a reconocer mi voz.", conversation_id="ce", quiet=True, language="es")
    assert "¿cómo te llamas?" in r["response"] and not calls, (r["response"], calls)
    assert spoken[-1][0] == "es"
    pipeline.dispatch_text("Me llamo Rosa.", conversation_id="ce", quiet=True, language="es")
    pipeline.dispatch_text("sí", conversation_id="ce", quiet=True, language="es")
    r = pipeline.dispatch_text("español", conversation_id="ce", quiet=True, language="es")
    assert r["voice_capture"]["kind"] == "wake" and r["response"].endswith("Tres. Dos. Uno.")
    assert not calls and spoken[-1][0] == "es"
    # "para" inside a session is stop (a command rule would make it "pause").
    r = pipeline.dispatch_text("para", conversation_id="ce", quiet=True, language="es")
    assert r["response"] == "Va, ya paré. No guardé nada.", r["response"]
    # The voice's language carries to the next follow-up's STT.
    profiles.save_person("Rosa", mic.base, {"id": "v1", "language": "es"})
    pipeline.dispatch_text("what time is it", conversation_id="cf", quiet=True, speaker="Rosa")
    assert conversation_state.languages.get("cf", {}).get("lang") == "es"
    pipeline.dispatch_text("what time is it", conversation_id="cg", quiet=True, speaker="Alex")
    assert "cg" not in conversation_state.languages
    # Fallback (no trainer): says so instead of trying.
    be.voice_trainer = None
    r = pipeline.dispatch_text("improve voice recognition", conversation_id="cw", quiet=True)
    assert "main server" in r["response"]


def test_spanish_session():
    """"Entrena mi voz" (a Spanish turn): the whole session talks Spanish,
    the card too; picking only English switches the instructions."""
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    tr, profiles, mic, wav = make(tmp)
    r = tr.text_turn("improve voice recognition", "s1", None, lang="es")
    assert r.lang == "es" and "¿cómo te llamas?" in r.say, r.say
    assert r.card["lang"] == "es" and r.card["step"]["prompt"] == "¿Cómo te llamas?"
    # A running session keeps its language, whatever STT says about one answer.
    r = tr.text_turn("Me llamo Rosa.", "s1", None, lang="en")
    assert r.lang == "es" and "Escuché Rosa" in r.say, r.say
    r = tr.text_turn("Sí.", "s1", None, lang="es")
    assert "¿Me vas a hablar en inglés, en español o en los dos?" in r.say
    r = tr.text_turn("Los dos.", "s1", None, lang="es")
    assert r.lang == "es" and r.say.startswith("Inglés y español, va.") and r.say.endswith("Tres. Dos. Uno.")
    assert r.card["step"]["sub"].startswith("Dilo una vez")
    sentences = []
    i = 0
    while not r.end and i < 40:
        assert r.lang == "es"
        if r.capture:
            if r.prompt:
                sentences.append((r.prompt_lang, r.say))
            r = tr.capture_turn("s1", r.capture["step"], wav, i != 0)
            i += 1
        else:
            if r.card["step"]["stage"] == "move":
                assert "listo" in r.card["step"]["sub"]
            r = tr.text_turn("listo", "s1", None, lang="es")
    assert r.end and r.say.startswith("¡Listo, Rosa!"), r.say
    assert "2 de 3 de cerca" in r.say and "De cerca, habla un poquito más fuerte" in r.say, r.say
    assert "¿quién soy?" in r.say and r.card["step"]["prompt"] == "Listo"
    # Bilingual: the English sentence is announced in Spanish as "en inglés".
    assert {lang for lang, _ in sentences} == {"en", "es"}
    assert any(lang == "en" and "en inglés" in say for lang, say in sentences)
    assert all("en inglés" not in say for lang, say in sentences if lang == "es")
    assert profiles.person("Rosa")["language"] == "both"
    # Answers in Spanish: who am I, the voices it knows.
    assert tr.text_turn("¿Quién soy?", "s2", "Rosa", lang="es").say == "Me suena a que eres Rosa."
    assert tr.text_turn("whose voices do you know", "s3", None, lang="es").say == "Conozco una voz: la de Rosa."


def test_language_pick_switches_the_instructions():
    tmp = Path(tempfile.mkdtemp(prefix="vt_"))
    tr, profiles, mic, wav = make(tmp)
    tr.text_turn("improve voice recognition", "e1", None)
    tr.text_turn("Sam", "e1", None)
    tr.text_turn("yes", "e1", None)
    r = tr.text_turn("Spanish", "e1", None)
    assert r.lang == "es" and r.say.startswith("Español, va."), r.say
    # And back: a Spanish start that picks only English goes English.
    tr2, *_ = make(Path(tempfile.mkdtemp(prefix="vt_")))
    tr2.text_turn("improve voice recognition", "e2", None, lang="es")
    tr2.text_turn("Sam", "e2", None, lang="es")
    tr2.text_turn("sí", "e2", None, lang="es")
    r = tr2.text_turn("inglés", "e2", None, lang="es")
    assert r.lang == "en" and r.say.startswith("English, got it."), r.say


def test_spanish_words_inside_a_session():
    for yes in ("Sí", "Órale", "Sale", "Va", "Ándale", "Está bien"):
        assert vt.YES_RE.search(yes), yes
    for ready in ("Listo", "Ya llegué", "Aquí estoy", "Sale"):
        assert vt.READY_RE.search(ready), ready
    assert vt.NO_RE.search("Nel")
    assert vt.OVER_RE.search("empezar de nuevo") and vt.IMPROVE_RE.search("mejorarla")
    assert vt.WHO_RE.search("¿Quién soy?")
    for start in ("mejora el reconocimiento de voz", "aprende a reconocerme", "improve my voice recognition",
                  "learn to recognize me", "set up voice recognition"):
        assert vt.RECOG_RE.search(start) and not vt.CLONE_RE.search(start), start
    for clone in ("train my voice", "record my voice", "entrena mi voz", "graba mi voz"):
        assert vt.CLONE_RE.search(clone) and not vt.RECOG_RE.search(clone), clone
    assert vt.REMOVE_RE.search("olvida mi voz") and vt.REMOVE_RE.search("bórrame mi voz")
    # Short Spanish commands are fixed rules, so the turn is Spanish for sure.
    from antigua_core.spanish import to_english_command
    assert to_english_command("Alexa, entrena mi voz") == "train my voice"
    assert to_english_command("Mejora el reconocimiento de voz") == "improve voice recognition"
    assert to_english_command("Aprende a reconocerme") == "improve voice recognition"
    assert to_english_command("Sigue mejorando el reconocimiento") == "keep improving voice recognition"
    assert to_english_command("¿Quién soy?") == "who am I"
    assert to_english_command("Bórrame mi voz") == "remove my voice"
    assert vt.parse_name("Me llamo Rosalinda") == "Rosalinda"
    assert vt.parse_name("Sí") is None and vt.parse_name("Listo") is None
    assert vt.parse_language("los dos") == "both" and vt.parse_language("solo español") == "es"
    # Every phrase has both languages and the same placeholders.
    import string
    for key, (en, es) in {**vt.SAY, **vt.CARD}.items():
        fields = lambda t: {f for _, f, _, _ in string.Formatter().parse(t) if f}
        assert es and fields(es) <= fields(en) | {"name"}, key


def test_train_my_voice_offers_recognition_for_now():
    """"Train my voice" is the (coming) phone-guided recording; until then it
    says so and offers recognition, in the asker's language."""
    tr, profiles, mic, wav = make(Path(tempfile.mkdtemp(prefix="vt_")))
    assert tr.handles("train my voice", "k1")
    r = tr.text_turn("train my voice", "k1", None)
    assert r.expects and "from your phone" in r.say and r.card is None
    r = tr.text_turn("yes", "k1", None)
    assert r.expects and "recognize your voice" in r.say and r.card["step"]["prompt"] == "What's your name?"
    r = tr.text_turn("entrena mi voz", "k2", None, lang="es")
    assert "desde tu celular" in r.say
    r = tr.text_turn("no", "k2", None, lang="es")
    assert r.end and "mejora el reconocimiento de voz" in r.say and tr.active() is None



def test_train_my_voice_hands_over_to_the_recorder():
    """With the phone recorder wired in, "train my voice" just says what to
    do (the recorder puts the QR up itself), in the asker's language."""
    tr, profiles, mic, wav = make(Path(tempfile.mkdtemp(prefix="vt_")))
    calls = []
    tr.record = lambda lang, speaker: calls.append((lang, speaker)) or f"scan ({lang})"
    r = tr.text_turn("train my voice", "k1", "Jordan")
    assert r.end and r.say == "scan (en)" and r.card is None and tr.active() is None
    r = tr.text_turn("entrena mi voz", "k2", None, lang="es")
    assert r.say == "scan (es)" and calls == [("en", "Jordan"), ("es", None)]
    assert tr.text_turn("improve voice recognition", "k3", None).card is not None

if __name__ == "__main__":
    test_train_my_voice_offers_recognition_for_now()
    test_spanish_session()
    test_language_pick_switches_the_instructions()
    test_spanish_words_inside_a_session()
    test_through_the_pipeline()
    test_admin_removal_reaches_a_running_server()
    test_full_session_and_commands()
    test_retry_skip_stop_and_resume()
    test_removing_your_voice_removes_its_clone()
    test_existing_profile_replace_and_names()
    print("ok")
