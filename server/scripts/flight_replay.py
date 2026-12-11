#!/usr/bin/env python3
"""Phase 0: replay recordings from flight_record.py.

  flight_replay.py [recording.jsonl ...]     (default: every recording)

For each flight and adsb poll cadence (30/60/120/240 s): when each milestone
fired, and the landing-ETA error (minutes, + = predicted late) at that moment
for
  fa     FlightAware's estimate as of the last fetch before that moment
  phys   now + distance left / ground speed + approach allowance
  blend  phys weighted in as the flight gets closer
Truth: landing = FlightAware's final actual (detector's touchdown otherwise);
gate-in = FlightAware's final actual.
Also: the residual (actual remaining − dist/gs) at every airborne sample, by
distance band, which is what the approach allowance is fitted from.
"""

import json
import statistics
import sys
from dataclasses import fields
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antigua_core import flights as F  # noqa: E402

REC = Path(__file__).resolve().parents[2] / "data" / "flight_recordings"
CT = ZoneInfo("America/Chicago")
APPROACH_ALLOW_S = {"IAH": 12 * 60, "HOU": 10 * 60}
CADENCES = (30, 60, 120, 240)


def hm(t):
    return datetime.fromtimestamp(t, CT).strftime("%H:%M") if t else "—"


def load(path):
    ev = [json.loads(line) for line in open(path)]
    fa = [e for e in ev if e["kind"] == "fa"]
    samples = []
    names = {f.name for f in fields(F.Sample)}
    for e in ev:
        if e["kind"] == "adsb":
            samples.append((e["t"], F.Sample(**{k: v for k, v in e["s"].items() if k in names})))
    return fa, samples


def leg_of(e):
    lg = e["leg"]
    for k in ("origin_coord", "dest_coord"):
        if lg.get(k):
            lg[k] = tuple(lg[k])
    return F.Leg(**lg)


def phys_eta(s: F.Sample, leg: F.Leg, now: float):
    if s.on_ground or not s.gs or s.lat is None or not leg.dest_coord:
        return None
    d = F.dist_nm((s.lat, s.lon), leg.dest_coord)
    return now + d / s.gs * 3600 + APPROACH_ALLOW_S.get(leg.dest, 11 * 60)


def analyse(path):
    fa, samples = load(path)
    if not fa or not samples:
        print(f"{path.name}: nothing yet ({len(fa)} FA, {len(samples)} adsb)")
        return None
    final = leg_of(fa[-1])
    truth_on = final.on.get("actual")
    truth_in = final.inn.get("actual")
    print(f"\n== {final.ident} {final.origin}->{final.dest} {final.aircraft}  "
          f"landed {hm(truth_on)} gate-in {hm(truth_in)}  FA fetches {len(fa)}  adsb samples {len(samples)}")
    first = leg_of(fa[0])
    residuals = []
    for cad in CADENCES:
        det = F.Detector(origin=first.origin_coord, dest=first.dest_coord)
        last_t = 0
        rows = []
        for t, s in samples:
            if t - last_t < cad - 1:
                continue
            last_t = t
            for m in det.step(s):
                known = [leg_of(e) for e in fa if e["t"] <= t]
                leg = known[-1] if known else first
                fa_eta = leg.best("on")
                ph = phys_eta(s, leg, t)
                on = truth_on or det.reached.get("landed")
                if ph and on:
                    d = F.dist_nm((s.lat, s.lon), leg.dest_coord)
                    w = min(1.0, max(0.0, 1 - d / 600))   # all physics inside 0 nm, all FA beyond 600
                    blend = w * ph + (1 - w) * fa_eta if fa_eta else ph
                else:
                    blend = None
                err = lambda x, on=on: None if not (x and on) else round((x - on) / 60, 1)  # noqa: E731
                rows.append((m, hm(det.reached[m]), err(fa_eta), err(ph), err(blend),
                             None if not on else round((on - t) / 60)))
            if cad == 30 and truth_on and not s.on_ground and s.gs and s.lat is not None:
                d = F.dist_nm((s.lat, s.lon), first.dest_coord)
                residuals.append((d, (truth_on - t) - d / s.gs * 3600))
        print(f"  every {cad:>3}s: " + "  ".join(
            f"{m}@{at}" for m, at, *_ in rows))
        if cad == 30:
            print(f"    {'milestone':<10}{'at':>6}{'to-land':>9}{'fa':>7}{'phys':>7}{'blend':>7}   (ETA error, min)")
            for m, at, e_fa, e_ph, e_bl, left in rows:
                print(f"    {m:<10}{at:>6}{str(left):>9}{str(e_fa):>7}{str(e_ph):>7}{str(e_bl):>7}")
    if truth_in and truth_on:
        print(f"  taxi-in actual {round((truth_in - truth_on) / 60)} min")
    return residuals


def main(paths):
    paths = [Path(p) for p in paths] or sorted(REC.glob("*.jsonl"))
    allres = []
    for p in paths:
        r = analyse(p)
        allres += r or []
    if allres:
        print("\nresidual (actual remaining − dist/gs), minutes, by distance band:")
        for lo, hi in ((0, 10), (10, 25), (25, 50), (50, 100), (100, 200), (200, 400), (400, 2000)):
            xs = [r / 60 for d, r in allres if lo <= d < hi]
            if xs:
                print(f"  {lo:>4}-{hi:<4} nm  n={len(xs):<4} median {statistics.median(xs):5.1f}  "
                      f"p10 {sorted(xs)[len(xs) // 10]:5.1f}  p90 {sorted(xs)[len(xs) * 9 // 10]:5.1f}")


if __name__ == "__main__":
    main(sys.argv[1:])
