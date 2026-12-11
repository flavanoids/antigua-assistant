"""How lively a voice sounds, measured (2026-12-09).

The ZONOS voices had the right pitch but sounded monotone. These numbers say why
and score a fix against the person's own recordings:

- hz: median pitch, the "tone" a fix must keep.
- range: how far the melody moves, 10th-90th percentile in semitones.
- accents: pitch peaks (>= 1.5 st over their neighbours) per voiced second,
  roughly the stressed words.
- loud_var: spread of loudness over the voiced frames, dB.
- silence: share of the take under -40 dB of its peak (dead air).
- end_rise: the last 0.35 s of voicing against the 0.6 s before it, semitones;
  a spoken question should end above 0.

Pure numpy, the same autocorrelation pitch as voice_match.f0_track, but kept
frame by frame so contours can be read.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

HOP_S = 0.01


def contour(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """(pitch Hz per 10 ms frame, NaN where unvoiced; frame level in dB)."""
    if x.ndim > 1:
        x = x.mean(axis=1)
    y = np.interp(np.arange(0, len(x) / sr, 1 / 16000), np.arange(len(x)) / sr, x)
    n = (len(y) - 640) // 160
    if n < 5:
        return np.full(0, np.nan), np.zeros(0)
    fr = y[np.arange(640)[None, :] + 160 * np.arange(n)[:, None]]
    fr = fr - fr.mean(axis=1, keepdims=True)
    rms = np.sqrt((fr ** 2).mean(axis=1))
    db = 20 * np.log10(rms + 1e-9)
    loud = rms >= 0.3 * np.sqrt((y ** 2).mean())
    ac = np.fft.irfft(np.abs(np.fft.rfft(fr, 1280)) ** 2)[:, :640]
    seg = ac[:, 40:229]
    lag = seg.argmax(axis=1) + 40
    ok = loud & (seg.max(axis=1) > 0.5 * ac[:, 0])
    f0 = np.where(ok, 16000 / lag, np.nan)
    # an octave jump against the running median is a tracking error, not melody
    med = np.nanmedian(f0) if ok.any() else np.nan
    if np.isfinite(med):
        f0[np.abs(12 * np.log2(f0 / med)) > 9] = np.nan
    return f0, db


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    out, start = [], None
    for i, m in enumerate(np.append(mask, False)):
        if m and start is None:
            start = i
        elif not m and start is not None:
            out.append((start, i))
            start = None
    return out


def _smooth(a: np.ndarray, k: int = 5) -> np.ndarray:
    if len(a) < k:
        return a
    return np.convolve(np.pad(a, k // 2, mode="edge"), np.ones(k) / k, mode="valid")


def _peaks(a: np.ndarray, prominence: float) -> int:
    """Local maxima standing prominence over the lowest point on each side."""
    n = 0
    for i in range(1, len(a) - 1):
        if a[i] >= a[i - 1] and a[i] > a[i + 1]:
            if a[i] - a[:i].min() >= prominence and a[i] - a[i + 1:].min() >= prominence:
                n += 1
    return n


@dataclass
class Liveliness:
    hz: float
    range: float
    accents: float
    loud_var: float
    silence: float
    end_rise: float
    seconds: float

    def row(self) -> str:
        return (f"{self.hz:5.0f} Hz  range {self.range:4.1f}  accents {self.accents:4.2f}/s  "
                f"loud {self.loud_var:4.1f} dB  silence {self.silence * 100:3.0f}%  end {self.end_rise:+4.1f}")


def measure(x: np.ndarray, sr: int) -> Liveliness | None:
    f0, db = contour(x, sr)
    voiced = np.isfinite(f0)
    if voiced.sum() < 30:
        return None
    hz = float(np.nanmedian(f0))
    st = 12 * np.log2(f0 / hz)
    p10, p90 = np.nanpercentile(st, [10, 90])
    accents = 0
    for a, b in _runs(voiced):
        if b - a >= 8:
            accents += _peaks(_smooth(st[a:b]), 1.5)
    peak_db = db.max()
    vi = np.nonzero(voiced)[0]
    tail, before = vi[-35:], vi[-95:-35]
    end_rise = float(np.median(st[tail]) - np.median(st[before])) if len(before) >= 20 else 0.0
    return Liveliness(hz=hz, range=float(p90 - p10), accents=accents / (voiced.sum() * HOP_S),
                      loud_var=float(np.std(db[voiced])), silence=float((db < peak_db - 40).mean()),
                      end_rise=end_rise, seconds=len(db) * HOP_S)


def mean(ms: list[Liveliness | None]) -> Liveliness | None:
    ms = [m for m in ms if m]
    if not ms:
        return None
    d = {k: float(np.mean([asdict(m)[k] for m in ms])) for k in asdict(ms[0])}
    d["hz"] = float(np.exp(np.mean([np.log(m.hz) for m in ms])))
    return Liveliness(**d)
