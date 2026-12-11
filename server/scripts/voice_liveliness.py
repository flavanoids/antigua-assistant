#!/usr/bin/env python3
"""Score how lively a ZONOS voice sounds, and search for livelier settings that
keep its pitch (2026-12-09; antigua_core/liveliness.py has the measures).

  voice_liveliness.py files A.wav B.wav ...        measure recordings or samples
  voice_liveliness.py sweep <pack> en cands.json   render candidate controls, pin each
                                                    to the live pitch, add likeness

cands.json: {"name": {"<zonos control>": dose, ...}, ...}. Each candidate is
rendered over the test lines and seeds, then its pitch.pitch is nudged until the
median pitch is within PIN_ST of the pack's live sound ("the tone stays").
Likeness asks antigua-zonos for speaker embeddings, which loads its speaker
encoder on the GPU and slows synthesis: restart antigua-zonos afterwards.
"""

from __future__ import annotations

import io
import os
import json
import sys
import uuid
from dataclasses import asdict
from pathlib import Path

import numpy as np
import soundfile as sf
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "server"))
from antigua_core import liveliness, voice_match  # noqa: E402

VOICES_DIR = Path("/etc/antigua/voices")
LINES = {
    "en": ["Oh, that's amazing news! I honestly didn't think the tomatoes would make it. What are you going to cook first?",
           "It's fifty-five and cloudy right now, heading for a high near sixty-two this afternoon.",
           "Okay, you have to hear this. Octopuses have three hearts, and two of them stop when they swim!"],
    "es": ["¡Qué buena noticia! No pensé que los tomates aguantaran el frío. ¿Y qué vas a cocinar primero?",
           "Ahorita hace trece grados y está nublado, con una máxima de diecisiete en la tarde."],
}
SEEDS = (1, 2, 3)          # 1 is the seed the house always speaks with
PIN_ST = 0.35              # a candidate's median pitch stays this close to the live sound
LIKENESS = os.environ.get("LIKENESS", "1") != "0"   # 0: skip it (no speaker encoder on the GPU)
MAX_PITCH_MOVE = 1.0       # pitch.pitch moves at most this far to get there: more costs the likeness
MAX_PAUSE_S, KEEP_PAUSE_S = 0.7, 0.55   # the TTS server's pause cap (kokoro_tts_server_flask)


def heard(x: np.ndarray, sr: int) -> np.ndarray:
    """The take as the house plays it: lead/tail trimmed, long pauses capped."""
    peak = float(np.abs(x).max())
    v = np.nonzero(np.abs(x) > peak * 0.01)[0]
    x = x[max(0, v[0] - int(0.04 * sr)): v[-1] + int(0.10 * sr)]
    hop = int(0.01 * sr)
    n = len(x) // hop
    quiet = np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(axis=1)) < peak * 0.01
    keep, parts, last, run = int(KEEP_PAUSE_S / 0.01), [], 0, 0
    for i, q in enumerate(np.append(quiet, False)):
        if q:
            run += 1
            continue
        if run * 0.01 > MAX_PAUSE_S:
            a = i - run
            parts.append(x[last:(a + keep // 2) * hop])
            last = (i - (keep - keep // 2)) * hop
        run = 0
    parts.append(x[last:])
    return np.concatenate(parts)


def files(paths: list[str]) -> None:
    for p in paths:
        x, sr = sf.read(p, dtype="float32")
        m = liveliness.measure(x, sr)
        print(f"{Path(p).name[:46]:46} {m.row() if m else '(too little voicing)'}")


def sweep(voice: str, lang: str, cands_path: str) -> None:
    pack = yaml.safe_load((VOICES_DIR / voice / "voice.yaml").read_text())
    snd = pack["sound"][lang]
    emb, cond = Path(snd["embedding"]), snd.get("conditions")
    session = "liveliness-" + uuid.uuid4().hex[:6]
    wav = voice_match.zonos_wav(emb, cond, session)
    like = voice_match.zonos_likeness(emb, session)

    def run(controls: dict, with_likeness: bool = False):
        ms, raw_sil, likes, rises = [], [], [], []
        for text in LINES[lang]:
            for seed in SEEDS:
                x, sr = sf.read(io.BytesIO(wav(text, controls, seed)), dtype="float32")
                r = liveliness.measure(x, sr)
                raw_sil.append(r.silence if r else 0)
                h = heard(x, sr)
                m = liveliness.measure(h, sr)
                ms.append(m)
                if text.endswith("?") and m:
                    rises.append(m.end_rise)
                if with_likeness and seed == 1:
                    likes.append(like(np.interp(np.arange(0, len(h) / sr, 1 / 24000),
                                                np.arange(len(h)) / sr, h).astype(np.float32), 24000))
        m = liveliness.mean(ms)
        return m, float(np.mean(raw_sil)), (float(np.mean(likes)) if likes else None), rises

    live = dict(snd.get("controls") or {})
    base, _, _, _ = run(live)
    print(f"{voice} {lang} live {live}\n  pin to {base.hz:.0f} Hz", flush=True)
    # pitch.pitch response, measured once: semitones of median pitch per dose
    probe = {**live, "pitch.pitch": live.get("pitch.pitch", 0) + 1.0}
    slope = 12 * np.log2(run(probe)[0].hz / base.hz) or 1.0
    cands = {"live": live, **json.loads(Path(cands_path).read_text())}
    results = {}
    for name, c in cands.items():
        c = dict(c)
        start = c.get("pitch.pitch", 0.0)
        seen = []   # (pitch dose, semitones off the live pitch)
        for _ in range(4):
            m, sil, _, _ = run(c)
            off = 12 * np.log2(m.hz / base.hz)
            seen.append((c.get("pitch.pitch", 0.0), off))
            if abs(off) <= PIN_ST or name == "live":
                break
            k = slope
            if len(seen) >= 2 and abs(seen[-1][0] - seen[-2][0]) > 0.05:   # this candidate's own response
                k = (seen[-1][1] - seen[-2][1]) / (seen[-1][0] - seen[-2][0])
                k = k if k > 0.3 else slope
            step = float(np.clip(-off / k, -0.75, 0.75))
            c["pitch.pitch"] = round(float(np.clip(c.get("pitch.pitch", 0.0) + step, start - MAX_PITCH_MOVE,
                                                   start + MAX_PITCH_MOVE)), 2)
        else:
            m, sil, _, _ = run(c)
            off = 12 * np.log2(m.hz / base.hz)
        if abs(off) > 2 * PIN_ST and name != "live":
            print(f"  {name:14} can't keep the pitch ({off:+.1f} st at pitch.pitch {c.get('pitch.pitch')}): dropped",
                  flush=True)
            continue
        m, sil, lk, rises = run(c, with_likeness=LIKENESS)
        results[name] = {"controls": c, **asdict(m), "raw_silence": sil, "likeness": lk,
                         "question_end": rises}
        print(f"  {name:14} {m.row()}  dead-air {sil * 100:3.0f}%  like {lk if lk is not None else float('nan'):.3f}  q-end {np.round(rises, 1).tolist()}", flush=True)
        print(f"  {'':14} {c}", flush=True)
    out = Path(cands_path).with_suffix(f".{voice}.{lang}.out.json")
    out.write_text(json.dumps(results, indent=1))
    print("wrote", out)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "files":
        files(sys.argv[2:])
    elif len(sys.argv) == 5 and sys.argv[1] == "sweep":
        sweep(*sys.argv[2:])
    else:
        sys.exit(__doc__)
