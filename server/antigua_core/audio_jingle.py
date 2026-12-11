"""The confirmation jingle appended to a spoken reply ("Done" + chime).

numpy, soundfile and scipy are TTS-host packages, so they are imported when a
jingle is first due; a host without them simply speaks without the chime.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_PAUSE_BEFORE_JINGLE_S = 0.18
_KOKORO_RATE = 24000  # the rate the 24k jingle was made at


def append(speech: Path, static_dir: Path) -> str | None:
    """Write speech + pause + jingle next to ``speech``.

    Args:
        speech: The speech WAV.
        static_dir: Where the jingles live.

    Returns:
        The combined file's path, or None when there is nothing to attach.
    """
    if not speech.is_file() or speech.stem.endswith("_confirmed"):
        return None
    jingle_24k = static_dir / "confirm_jingle_24k.wav"
    jingle_std = static_dir / "confirm_jingle.wav"
    if not jingle_24k.is_file() and not jingle_std.is_file():
        return None
    out_path = speech.with_name(f"{speech.stem}_confirmed.wav")
    if out_path.is_file() and out_path.stat().st_size > 0:
        return str(out_path)

    import numpy as np
    import soundfile as sf

    data, sr = sf.read(str(speech), dtype="int16")
    if sr == _KOKORO_RATE and jingle_24k.is_file():
        jdata, _ = sf.read(str(jingle_24k), dtype="int16")
    else:
        jdata, jsr = sf.read(str(jingle_std if jingle_std.is_file() else jingle_24k), dtype="int16")
        if jsr != sr:
            from scipy import signal

            gcd = np.gcd(sr, jsr)
            jdata = signal.resample_poly(jdata, sr // gcd, jsr // gcd).astype(np.int16)

    pause_samples = int(sr * _PAUSE_BEFORE_JINGLE_S)
    if data.ndim == 1:
        pause = np.zeros(pause_samples, dtype=np.int16)
        if jdata.ndim > 1:
            jdata = np.mean(jdata, axis=1).astype(np.int16)
    else:
        pause = np.zeros((pause_samples, data.shape[1]), dtype=np.int16)
        if jdata.ndim == 1:
            jdata = np.column_stack([jdata] * data.shape[1])

    combined = np.concatenate([data, pause, jdata])
    tmp_out = out_path.with_suffix(".tmp.wav")
    sf.write(str(tmp_out), combined, sr, subtype="PCM_16")
    tmp_out.replace(out_path)
    return str(out_path)
