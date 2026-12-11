#!/usr/bin/env python3
"""The empty room's voice, for speaker ID (natural follow-ups plan, Phase 0a).

An enrolled profile made from noisy clips can end up matching the empty
kitchen better than the person (it happened: one profile scored 0.65 against
empty-room clips). This keeps a centroid of empty-kitchen clips next to the
profiles; speaker ID then rejects a clip that sounds more like the room than
like its best match (SpeakerProfiles.identify).

Usage:
    python3 room_noise.py build          # from data/voice_dataset (clips with no speech)
    python3 room_noise.py mode log       # only log what it would reject (default after build)
    python3 room_noise.py mode on        # reject
    python3 room_noise.py mode off
    python3 room_noise.py show

Turn it on only after everyone's voice is trained: a profile that is mostly
room noise stops matching anyone at all.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from antigua_core import settings  # noqa: E402
from antigua_core.speaker_id import SpeakerProfiles  # noqa: E402

DATASET = settings.DATA_DIR / "voice_dataset"


def _unit(v):
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return [x / n for x in v]


def build(dataset: Path) -> None:
    import numpy as np
    labels = json.loads((dataset / "labels.json").read_text())
    emb = np.load(dataset / "emb.npy")
    rows = [i for i, x in enumerate(labels) if not x.get("speech_s")]
    if len(rows) < 10:
        sys.exit(f"only {len(rows)} empty-room clips in {dataset}; need at least 10")
    vecs = [_unit(emb[i].tolist()) for i in rows]
    centroid = _unit([sum(col) / len(vecs) for col in zip(*vecs)])
    SpeakerProfiles().set_room_noise(centroid, clips=len(rows), made=time.strftime("%Y-%m-%d"))
    print(f"room noise: {len(rows)} empty-room clips; mode {SpeakerProfiles().room_noise()['mode']}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--dataset", type=Path, default=DATASET)
    m = sub.add_parser("mode")
    m.add_argument("mode", choices=("off", "log", "on"))
    sub.add_parser("show")
    a = ap.parse_args()
    if a.cmd == "build":
        build(a.dataset)
    elif a.cmd == "mode":
        SpeakerProfiles().set_room_noise(mode=a.mode)
        print(f"room-noise guard: {a.mode} (restart not needed: the server reloads the file)")
    else:
        n = SpeakerProfiles().room_noise()
        print({k: v for k, v in n.items() if k != "centroid"} if n else "no room-noise centroid")


if __name__ == "__main__":
    main()
