#!/usr/bin/env python3
"""Make a voice pack from someone's recordings (voice packs Phase 4).

    voice_pack_new.py <id> --name <Name> --consent-by <who agreed> --en a.m4a b.m4a ... [--es c.m4a ...]
    voice_pack_new.py --session data/voice_recordings/<name>_<time>/      ("train my voice")

1. Each recording becomes a ZONOS speaker embedding (antigua-zonos /v2/speakers);
   they are averaged into /etc/antigua/voices/<id>_<lang>.embedding.npy. A
   recording far from the rest (noise, another person) is reported, and with
   --session left out.
2. The pack folder /etc/antigua/voices/<id>/ is made from voices/_template with
   the name, consent and embeddings filled in, or with --style-from another
   pack's personality (persona.md, lines.yaml, style).
3. --match: the pitch is matched to their recordings (voice_match.py), and the
   vowel tilt measured from them, as the 12-06 listening session did by hand.
4. Sample lines are rendered into <id>/samples/, to listen to.

--session does it all from a phone-guided recording session (voice_record.py):
name and consent from session.json, only the takes that passed their checks,
the house voice's personality, --match, then antigua-zonos restarted (the
speaker encoder slows it ~4x until then). The last line printed is JSON for
voice_offer.py.

Nothing speaks in it until the TTS server reloads packs. Voice data never
goes in git (see .gitignore). Needs a consent line: a pack without one doesn't load.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.request
import uuid
from datetime import date
from pathlib import Path

import numpy as np
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "server"))
from antigua_core import voice_match, voices  # noqa: E402

SAMPLES = {
    "en": ["Your ten minute pasta timer is done.",
           "It's sixty-eight degrees and clear right now, with a high of seventy-four.",
           "Well, honestly, I think the second one sounds better, but I could be talked out of it.",
           "Okay, I'm all ears. What's going on?"],
    "es": ["Tu temporizador de diez minutos ya terminó.",
           "Pues, la verdad, creo que el segundo suena mejor."],
}
OUTLIER_COS = 0.85
GENDER_HZ = 165            # a reading voice under this: grammar_gender m (a guess, noted in voice.yaml)
MIN_TAKES = 3              # per language, with --session: fewer and that language uses the English voice


def embed(clips: list[Path]) -> tuple[np.ndarray, list[float]]:
    """Average speaker embedding of clips (kept at their mean length), and each clip's
    cosine to it."""
    session = "voicepack-" + uuid.uuid4().hex[:8]
    vecs = [voice_match.speaker_vec(voice_match.wav24k(c), c.stem, session) for c in clips]
    m = np.stack(vecs)
    avg = m.mean(axis=0)
    avg *= np.linalg.norm(m, axis=1).mean() / np.linalg.norm(avg)
    cos = [float(v @ avg / np.linalg.norm(v) / np.linalg.norm(avg)) for v in vecs]
    return avg.astype(np.float32), cos


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_") or "voice"


def session_takes(folder: Path) -> tuple[dict, dict[str, dict[str, list[Path]]]]:
    """session.json and its passed takes: {lang: {"read": [...], "free": [...]}}."""
    meta = json.loads((folder / "session.json").read_text())
    out: dict[str, dict[str, list[Path]]] = {}
    for pid, take in sorted(meta.get("takes", {}).items()):
        wav = folder / f"{pid}.wav"
        if take.get("verdict") != "ok" or not wav.is_file():
            continue
        lang = pid[:2].lower()
        if lang in ("en", "es"):
            out.setdefault(lang, {"read": [], "free": []})["free" if "FREE" in pid else "read"].append(wav)
    return meta, out


def wait_zonos(restart: bool) -> None:
    if restart:
        subprocess.run(["systemctl", "restart", "antigua-zonos"], check=True)
    for _ in range(90):
        try:
            urllib.request.urlopen(voice_match.ZONOS + "/v2/capabilities", timeout=2).read()
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError("antigua-zonos didn't come back")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("id", nargs="?", help="pack id: lowercase letters, digits, _ (--session: from the name)")
    ap.add_argument("--session", type=Path, help="a voice_record.py session folder: everything from it")
    ap.add_argument("--name", help='spoken name, as in "switch to <Name>\'s voice"')
    ap.add_argument("--consent-by", help="who agreed to their voice being used")
    ap.add_argument("--date", default=date.today().isoformat(), help="when they agreed (default today)")
    ap.add_argument("--gender", choices=("f", "m"), help="grammatical gender for Spanish (--session: a guess"
                    " from their pitch; default f)")
    ap.add_argument("--person", help="their name in speaker ID, if not the consent name")
    ap.add_argument("--en", nargs="+", type=Path, default=[], help="English recordings (scripted)")
    ap.add_argument("--es", nargs="+", type=Path, default=[], help="Spanish recordings (default: English voice)")
    ap.add_argument("--en-free", nargs="+", type=Path, default=[], help="English free talk (pitch target)")
    ap.add_argument("--es-free", nargs="+", type=Path, default=[], help="Spanish free talk (pitch target)")
    ap.add_argument("--style-from", help="copy this pack's persona.md, lines.yaml and style ('house': the default)")
    ap.add_argument("--match", action="store_true", help="match pitch and tilt to the recordings")
    ap.add_argument("--restart-zonos", action="store_true", help="restart antigua-zonos when done")
    ap.add_argument("--root", type=Path, default=voices.VOICES_DIR)
    ap.add_argument("--force", action="store_true", help="replace an existing pack")
    a = ap.parse_args(argv)

    recs: dict[str, dict[str, list[Path]]] = {}
    if a.session:
        meta_s, recs = session_takes(a.session)
        if not meta_s.get("finished") or not (meta_s.get("consent") or {}).get("by"):
            ap.error(f"{a.session}: session not finished, or no consent")
        a.name = a.name or meta_s["name"]
        a.consent_by = meta_s["consent"]["by"]
        a.date = str(meta_s["consent"].get("at") or a.date)[:10]
        a.person = a.person or meta_s.get("name")
        a.style_from = a.style_from or "house"
        a.match = a.restart_zonos = True
        recs = {lang: r for lang, r in recs.items() if len(r["read"]) + len(r["free"]) >= MIN_TAKES}
        if "en" not in recs and "es" in recs:      # Spanish only: it speaks English in that voice too
            recs = {"en": recs["es"]}
        a.id = a.id or slug(a.name)
        if (a.root / a.id).exists() and not a.force:
            a.id = f"{a.id}_{date.today():%Y%m%d}"   # a second recording of someone: offered as new
    else:
        for lang, clips, free in (("en", a.en, a.en_free), ("es", a.es, a.es_free)):
            if clips or free:
                recs[lang] = {"read": list(clips), "free": list(free)}
    if not (a.id and a.name and a.consent_by):
        ap.error("needs an id, --name and --consent-by (or --session)")
    if not a.id.replace("_", "").isalnum() or a.id != a.id.lower() or a.id.startswith("_"):
        ap.error("id: lowercase letters, digits and _, not starting with _")
    if "en" not in recs:
        ap.error("--en needs at least one recording (three or more, a minute each, is better)")
    for r in recs.values():
        for clip in r["read"] + r["free"]:
            if not clip.is_file():
                ap.error(f"no such recording: {clip}")
    folder = a.root / a.id
    if folder.exists() and not a.force:
        ap.error(f"{folder} exists; --force to replace it")

    sound: dict[str, Path] = {}
    for lang, r in recs.items():
        clips = r["read"] + r["free"]
        print(f"{lang}: embedding {len(clips)} recording(s)…")
        avg, cos = embed(clips)
        for clip, c in zip(clips, cos):
            flag = "  <- unlike the rest: noise, or someone else?" if c < OUTLIER_COS else ""
            print(f"  {clip.name}: {c:.3f}{flag}")
        if a.session and sum(c >= OUTLIER_COS for c in cos) >= MIN_TAKES and min(cos) < OUTLIER_COS:
            keep = [c >= OUTLIER_COS for c in cos]
            r["read"] = [p for p, k in zip(clips, keep) if k and p in r["read"]]
            r["free"] = [p for p, k in zip(clips, keep) if k and p in r["free"]]
            avg, _ = embed(r["read"] + r["free"])
            print(f"  left out {keep.count(False)} unlike recording(s)")
        emb = a.root / f"{a.id}_{lang}.embedding.npy"
        buf = io.BytesIO()
        np.save(buf, avg)
        emb.write_bytes(buf.getvalue())
        emb.chmod(0o600)
        sound[lang] = emb

    gender_note = None
    if a.gender is None and a.session:       # Spanish "lista"/"listo": a guess, said in voice.yaml
        rec = recs["en"]
        st = voice_match.stats([voice_match.f0_track(*voice_match.read_audio(p)) for p in rec["read"] or rec["free"]])
        a.gender = "m" if st and st.hz < GENDER_HZ else "f"
        gender_note = (f"grammar_gender {a.gender}: a guess from their pitch "
                       f"({st.hz:.0f} Hz)" if st else f"grammar_gender {a.gender}: default") + "; fix it if wrong."
    a.gender = a.gender or "f"
    house = voices.default()
    style_src = None
    if a.style_from:
        style_src = house if a.style_from == "house" else voices.packs().get(a.style_from)
        if style_src is None or style_src.path is None:
            style_src = None
            print(f"--style-from {a.style_from}: no such pack; using the template")
    if folder.exists():
        shutil.rmtree(folder)
    shutil.copytree(REPO / "voices" / "_template", folder)
    if style_src is not None:
        for f in ("persona.md", "lines.yaml"):
            if (style_src.path / f).is_file():
                shutil.copyfile(style_src.path / f, folder / f)

    def base_sound(lang: str) -> dict:
        s = house.sound.get(lang) or house.sound.get("en")
        out = {}
        if s and s.controls:
            out["controls"] = {k: v for k, v in s.controls.items() if not k.startswith("pitch.")}
        if s and s.conditions:
            out["conditions"] = s.conditions
        if s and s.tilt_db is not None:
            out["tilt_db"] = s.tilt_db
        return out

    meta = {"name": a.name, "aliases": [], "default": False,
            "consent": {"by": a.consent_by, "date": a.date}, "grammar_gender": a.gender,
            "sound": {lang: {"embedding": str(p), **base_sound(lang)} for lang, p in sound.items()},
            "style": dict(style_src.style) if style_src else {}, "topics": []}
    if a.person:
        meta["person"] = a.person

    notes = []
    if a.match:
        session = "voicepack-match-" + uuid.uuid4().hex[:6]
        for lang, emb in sound.items():
            snd = meta["sound"][lang]
            m = voice_match.match(lang, recs[lang], snd.get("controls") or {"expressive.expressive": 2},
                                  voice_match.zonos_render(emb, snd.get("conditions"), session),
                                  voice_match.zonos_likeness(emb, session))
            snd["controls"] = {**(snd.get("controls") or {}), **m.pick.controls}
            if m.tilt_db is not None:
                snd["tilt_db"] = round(m.tilt_db, 1)
            notes.append(m.comment() + (f"; tilt {m.tilt_db:.1f} dB from theirs" if m.tilt_db is not None else ""))
            print(notes[-1])
    if "en" in sound and "es" not in sound and len(recs) == 1:
        notes.append("es: no Spanish takes; speaks Spanish in the English voice")

    header = [f"Made by voice_pack_new.py on {date.today().isoformat()}"
              + (f" from {a.session.name}" if a.session else "") + "."]
    if style_src:
        header.append(f"persona.md, lines.yaml and style copied from {style_src.id} (the house's personality).")
    header += notes + ([gender_note] if gender_note else [])
    header.append("Restart antigua-tts (or POST /voices/reload) to hear it. See voices/_template/voice.yaml.")
    (folder / "voice.yaml").write_text("".join(f"# {h}\n" for h in header)
                                      + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True))
    pack = voices.load_pack(folder)          # the loader's checks, now

    samples = folder / "samples"
    samples.mkdir(exist_ok=True)
    for lang in ("en", "es"):
        emb = sound.get(lang) or sound["en"]
        snd = pack.sound.get(lang) or pack.sound["en"]
        wav = voice_match.zonos_wav(Path(emb), snd.conditions, "voicepack-samples")
        for i, line in enumerate(SAMPLES[lang], 1):
            (samples / f"{lang}_{i}.wav").write_bytes(wav(line, snd.controls or {"expressive.expressive": 2}, 7))
    for p in folder.rglob("*"):
        p.chmod(0o700 if p.is_dir() else 0o600)
    if a.restart_zonos:
        wait_zonos(restart=True)
    print(f"\nPack {pack.id} ({pack.name}) made in {folder}.")
    print(f"  Listen: {samples}/")
    if not style_src:
        print(f"  Fill in: {folder}/persona.md (in {pack.name}'s own words) and lines.yaml")
    print("  Then: POST :5500/voices/reload (or restart antigua-tts), and deploy_fallback.sh --voices-only")
    print(f'  Say: "Alexa, switch to {pack.name}\'s voice"')
    print(json.dumps({"pack": pack.id, "name": pack.name, "langs": sorted(sound), "notes": notes}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
