#!/usr/bin/env python3
"""Tests for the Doppler radar assessment and trajectory module."""

import sys
from datetime import UTC, datetime
from pathlib import Path

import _isolated  # noqa: F401
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))

from antigua_core import radar as r
from antigua_core.tts_text import clean_for_tts

HOME_LAT = 29.76
HOME_LON = -95.36


def test_bearing_and_compass():
    assert r.bearing_to_compass(0) == "north"
    assert r.bearing_to_compass(45) == "northeast"
    assert r.bearing_to_compass(90) == "east"
    assert r.bearing_to_compass(135) == "southeast"
    assert r.bearing_to_compass(180) == "south"
    assert r.bearing_to_compass(225) == "southwest"
    assert r.bearing_to_compass(270) == "west"
    assert r.bearing_to_compass(315) == "northwest"
    assert r.bearing_to_compass(359) == "north"


def test_intensity_classification():
    assert r.classify_intensity(18) == "light drizzle"
    assert r.classify_intensity(25) == "light rain"
    assert r.classify_intensity(38) == "moderate rain"
    assert r.classify_intensity(48) == "heavy rain"
    assert r.classify_intensity(58) == "very heavy rain"   # "severe" is hail/rotation only


def test_trajectory_direct_hit():
    # Cell 15 miles SW (heading NE at 30 mph directly toward home)
    cell_lat = HOME_LAT - (15.0 / 69.17) * 0.7071
    cell_lon = HOME_LON - (15.0 / 69.17) * 0.7071 / 0.8679
    res = r.calculate_cell_trajectory(HOME_LAT, HOME_LON, cell_lat, cell_lon, speed_mph=30, heading_deg=45)
    assert res["is_approaching"] is True
    assert res["will_hit"] is True
    assert abs(res["closest_dist"]) < 1.0
    assert 28 <= res["eta_min"] <= 32


def test_trajectory_near_miss_pass_north():
    # Cell 15 miles West, moving NE at 30 mph (should pass North of us)
    cell_lat = HOME_LAT
    cell_lon = HOME_LON - (15.0 / 69.17) / 0.8679
    res = r.calculate_cell_trajectory(HOME_LAT, HOME_LON, cell_lat, cell_lon, speed_mph=30, heading_deg=45)
    assert res["is_approaching"] is True
    assert res["will_hit"] is False
    assert 9.0 <= res["closest_dist"] <= 12.0
    assert r.bearing_to_compass(res["pass_bearing"]) == "northwest"


def test_trajectory_moving_away():
    # Cell 10 miles East, moving East at 20 mph
    cell_lat = HOME_LAT
    cell_lon = HOME_LON + (10.0 / 69.17) / 0.8679
    res = r.calculate_cell_trajectory(HOME_LAT, HOME_LON, cell_lat, cell_lon, speed_mph=20, heading_deg=90)
    assert res["is_approaching"] is False
    assert res["will_hit"] is False
    assert res["eta_min"] is None


def test_parse_nexrad_geojson_and_phrasing():
    now = datetime.now(UTC)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Synthetic GeoJSON with 3 cells:
    # Cell 1: Approaching from SW, 42 dBZ (moderate rain), 24 knots, heading NE (from 225 -> heading 45)
    # Cell 2: 12 miles West, 56 dBZ (severe storm), hail prob 70%
    data = {
        "features": [
            {
                "geometry": {
                    "coordinates": [
                        HOME_LON - (14.0 / 69.17) * 0.7071 / 0.8679,
                        HOME_LAT - (14.0 / 69.17) * 0.7071,
                    ]
                },
                "properties": {
                    "valid": now_str,
                    "drct": 225,  # moving toward 45 (NE)
                    "sknt": 26,   # ~30 mph
                    "max_dbz": 36,
                    "poh": 10,
                },
            }
        ]
    }

    assessment = r.parse_nexrad_geojson(data, HOME_LAT, HOME_LON, now=now)
    assert len(assessment.cells) == 1
    assert len(assessment.will_hit) == 1
    assert assessment.will_hit[0].will_hit is True

    spoken = r.phrase_radar(assessment)
    assert "moderate rain" in spoken
    assert "southwest" in spoken
    assert "reach us" in spoken

    # Word count constraint (<= 25 words)
    words = spoken.split()
    assert len(words) <= 25, f"Spoken phrase too long ({len(words)} words): {spoken}"

    # Verify TTS compatibility
    tts_spoken = clean_for_tts(spoken)
    assert tts_spoken


def test_phrase_radar_overhead():
    cell = r.StormCell(
        lat=HOME_LAT,
        lon=HOME_LON,
        dbz=48,
        speed_mph=20,
        heading_deg=45,
        distance_mi=0.5,
        bearing_deg=0,
    )
    assessment = r.RadarAssessment(cells=[cell], overhead=cell)
    spoken = r.phrase_radar(assessment)
    assert spoken == "Heavy rain is right over us."
    assert len(spoken.split()) <= 25
    assert clean_for_tts(spoken)


def test_phrase_radar_near_miss():
    cell = r.StormCell(
        lat=HOME_LAT,
        lon=HOME_LON - 0.2,
        dbz=46,
        speed_mph=25,
        heading_deg=45,
        distance_mi=15,
        bearing_deg=270,
        is_approaching=True,
        closest_dist_mi=8,
        pass_bearing=0,
        will_hit=False,
    )
    assessment = r.RadarAssessment(cells=[cell], approaching=[cell])
    spoken = r.phrase_radar(assessment)
    assert "pass about 8 miles north of us" in spoken
    assert len(spoken.split()) <= 25
    assert clean_for_tts(spoken)


def test_phrase_radar_clear():
    assessment = r.RadarAssessment(cells=[], scan_radius_mi=40.0)
    spoken = r.phrase_radar(assessment)
    assert "Radar is clear within 40 miles" in spoken
    assert len(spoken.split()) <= 25
    assert clean_for_tts(spoken)


# ── The mosaic at the house ─────────────────────────────────────────────────


def _frame_with(blobs):
    """A synthetic GridFrame around HOME; blobs = [(east_mi, north_mi, radius_mi, dbz)]."""
    import numpy as np
    west, south, cols, rows = r.RadarProvider._bbox(HOME_LAT, HOME_LON)
    north = south + rows * r._RES_DEG
    lats = north - (np.arange(rows) + 0.5) * r._RES_DEG
    lons = west + (np.arange(cols) + 0.5) * r._RES_DEG
    y = ((lats - HOME_LAT) * 69.17)[:, None]
    x = ((lons - HOME_LON) * 69.17 * __import__("math").cos(__import__("math").radians(HOME_LAT)))[None, :]
    dbz = np.zeros((rows, cols), np.float32)
    for ex, ny, rad, val in blobs:
        dbz[np.hypot(x - ex, y - ny) <= rad] = val
    return r.GridFrame(dbz, west, north, datetime.now(UTC))


def test_decode_dbz_palette():
    import numpy as np
    pal = bytes.fromhex(r._PALETTE_HEX)
    idx = [0, 64, 104, 144, 180]                      # -32, 0, 20, 40, 58 dBZ
    rgba = np.array([[list(pal[i * 3:i * 3 + 3]) + [255] for i in idx]], np.uint8)
    rgba[0, 0, 3] = 0                                 # transparent = no echo
    assert r.decode_dbz(rgba).tolist() == [[0.0, 0.0, 20.0, 40.0, 58.0]]


def test_estimate_motion_direction():
    import numpy as np
    a = np.zeros((200, 240), np.float32)
    a[90:110, 100:130] = 40
    b = np.roll(np.roll(a, 3, axis=1), -2, axis=0)    # 3 px east, 2 px north
    speed, heading = r.estimate_motion(a, b, 10, 30.0)
    assert 5 < speed < 9 and 40 < heading < 65
    assert r.estimate_motion(a * 0, b * 0, 10, 30.0) is None   # nothing to track


def test_median_motion_outvotes_a_bad_pair():
    speed, heading = r.median_motion([(32.4, 26.4), (34.2, 31.8), (62.2, 25.7)])
    assert 30 < speed < 36 and 24 < heading < 32
    assert r.median_motion([None, None]) is None


def test_grid_rain_arriving():
    # Moderate rain 10 mi SW, the field moving NE at 30 mph: ~20 min out.
    f = _frame_with([(-7.07, -7.07, 3.0, 35)])
    g = r.assess_grid(f, HOME_LAT, HOME_LON, (30.0, 45.0))
    assert not g.raining_here
    assert 10 <= g.arrival_min <= 20
    assert r.bearing_to_compass(g.arrival_from) == "southwest"
    spoken = r.phrase_radar(r.RadarAssessment(grid=g))
    assert spoken.startswith("Yes — moderate rain about") and "reach us" in spoken
    assert "should get there in about" in r.for_elsewhere(spoken)
    assert len(spoken.split()) <= 25 and clean_for_tts(spoken)


def test_grid_rain_passing_by_is_not_arriving():
    # Same rain, moving north: it passes 7 mi west of the house.
    g = r.assess_grid(_frame_with([(-7.07, -7.07, 3.0, 35)]), HOME_LAT, HOME_LON, (30.0, 0.0))
    assert g.arrival_min is None and g.nearest_mi is not None
    assert "isn't headed our way" in r.phrase_radar(r.RadarAssessment(grid=g))


def test_grid_raining_here_and_stop():
    # Rain over the house, 4 mi of it upstream (SW), moving NE at 24 mph.
    g = r.assess_grid(_frame_with([(0, 0, 1.5, 32), (-1.5, -1.5, 2.0, 32)]),
                      HOME_LAT, HOME_LON, (24.0, 45.0))
    assert g.raining_here and not g.stop_open
    assert 3 <= g.stop_min <= 12
    spoken = r.phrase_radar(r.RadarAssessment(grid=g))
    assert spoken.startswith("Moderate rain is falling here right now. It should let up")


def test_grid_speckle_is_not_rain():
    import numpy as np
    f = _frame_with([])
    f.dbz[::7, ::7] = 45                              # isolated pixels: clutter
    g = r.assess_grid(f, HOME_LAT, HOME_LON, (20.0, 0.0))
    assert not g.raining_here and g.nearest_mi is None
    assert np.count_nonzero(f.dbz) > 0


def test_rain_watch_heads_up_once():
    w = r.RainWatch(lead_min=30, quiet_min=45)
    t = 0.0
    due = r.RainGrid(valid=datetime.now(UTC), arrival_min=25, arrival_dbz=35, arrival_from=225)
    assert w.step(due, t) is None                     # one frame could be a blip
    said = w.step(due, t + 300)
    assert said and said.startswith("Heads up — moderate rain is coming in from the southwest")
    wet = r.RainGrid(valid=datetime.now(UTC), raining_here=True, here_dbz=35)
    assert w.step(wet, t + 600) is None               # already warned
    dry = r.RainGrid(valid=datetime.now(UTC))
    assert w.step(dry, t + 900) is None
    assert w.step(due, t + 900 + 30 * 60) is None     # not quiet long enough yet
    assert w.step(dry, t + 900 + 35 * 60) is None
    assert w.step(dry, t + 900 + 81 * 60) is None     # 46 min dry: episode over
    assert w.step(due, t + 900 + 85 * 60) is None
    assert w.step(due, t + 900 + 90 * 60)             # a new episode warns again


def test_rain_watch_started_without_warning():
    w = r.RainWatch()
    dry = r.RainGrid(valid=datetime.now(UTC))
    wet = r.RainGrid(valid=datetime.now(UTC), raining_here=True, here_dbz=27)
    assert r.RainWatch().step(wet, 0) is None         # already raining at boot: quiet
    assert w.step(dry, 0) is None
    assert w.step(wet, 300) == "It's started raining — light rain here now."
    assert w.step(wet, 600) is None


def test_provider_caches_per_location():
    p = r.RadarProvider(home_lat=HOME_LAT, home_lon=HOME_LON)
    calls = []

    def fake_fetch(lat, lon, radius):
        calls.append((lat, lon))
        a = r.RadarAssessment()
        p._cache[p._key(lat, lon)] = (a, __import__("time").time())
        return a

    p._fetch = fake_fetch
    online, r.netstatus.online = r.netstatus.online, lambda: True
    try:
        home = p.get()
        assert p.get() is home and len(calls) == 1
        assert p.get(39.74, -104.99) is not home and len(calls) == 2
    finally:
        r.netstatus.online = online


def run():
    test_bearing_and_compass()
    test_intensity_classification()
    test_trajectory_direct_hit()
    test_trajectory_near_miss_pass_north()
    test_trajectory_moving_away()
    test_parse_nexrad_geojson_and_phrasing()
    test_phrase_radar_overhead()
    test_phrase_radar_near_miss()
    test_phrase_radar_clear()
    test_decode_dbz_palette()
    test_estimate_motion_direction()
    test_median_motion_outvotes_a_bad_pair()
    test_grid_rain_arriving()
    test_grid_rain_passing_by_is_not_arriving()
    test_grid_raining_here_and_stop()
    test_grid_speckle_is_not_rain()
    test_rain_watch_heads_up_once()
    test_rain_watch_started_without_warning()
    test_provider_caches_per_location()
    print("All radar unit tests passed successfully!")


if __name__ == "__main__":
    run()
