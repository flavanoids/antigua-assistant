#!/usr/bin/env python3
"""Tests for antigua_core.liveliness: the measures behind the 2026-12-09
livelier-voices tuning. Synthetic tones, no models.

Run: python3 tests/test_liveliness.py   (also works under pytest)
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import liveliness

SR = 24000


def tone(hz_path: np.ndarray) -> np.ndarray:
    """A buzzy voiced tone following a pitch path (Hz per sample)."""
    ph = 2 * np.pi * np.cumsum(hz_path) / SR
    return (0.3 * np.sin(ph) + 0.1 * np.sin(2 * ph)).astype(np.float32)


def test_flat_tone_has_no_range_and_steady_pitch():
    m = liveliness.measure(tone(np.full(2 * SR, 200.0)), SR)
    assert abs(m.hz - 200) < 4
    assert m.range < 0.5 and m.accents == 0


def test_melody_has_range_and_accents():
    t = np.arange(3 * SR) / SR
    m = liveliness.measure(tone(200 * 2 ** (3 * np.sin(2 * np.pi * 0.8 * t) / 12)), SR)
    assert m.range > 4, m
    assert m.accents > 0.5, m


def test_end_rise_sign():
    t = np.arange(2 * SR) / SR
    up = liveliness.measure(tone(np.where(t < 1.5, 200.0, 250.0)), SR)
    down = liveliness.measure(tone(np.where(t < 1.5, 200.0, 160.0)), SR)
    assert up.end_rise > 2 and down.end_rise < -2


def test_silence_share():
    x = np.concatenate([tone(np.full(SR, 200.0)), np.zeros(SR, np.float32)])
    assert 0.4 < liveliness.measure(x, SR).silence < 0.6


def test_too_little_voicing_is_none():
    assert liveliness.measure(np.zeros(SR, np.float32), SR) is None


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q", "--noconftest", "-p", "no:cacheprovider"]))
