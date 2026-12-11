"""Radar skill: is it raining here, when does rain arrive or stop, and storm cells.

Two IEM (Iowa Environmental Mesonet) sources:
- The NEXRAD base-reflectivity mosaic at the house (RainGrid): raining now,
  nearest rain, the rain field's motion, arrival and stop times. This is what
  answers "is it raining / is rain coming", and what RainWatch speaks from.
- NEXRAD Level III storm attributes (StormCell): tracked thunderstorm cells,
  their hail/rotation flags, and a motion fallback. Used alone only when the
  mosaic can't be fetched.

Follows Antigua's deterministic principles: fast, pure phrasing, TTS-friendly,
<= 25 words per answer.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime

from . import netstatus, settings

log = logging.getLogger("antigua_core")

_STORMS_URL = "https://mesonet.agron.iastate.edu/geojson/nexrad_attr.geojson"
_DEFAULT_SCAN_RADIUS_MI = 40.0
_HIT_TOLERANCE_MI = 4.0
_OVERHEAD_RADIUS_MI = 2.5
_MAX_STORM_AGE_S = 20 * 60  # 20 minutes
_DEDUPE_MI = 7.5
_KM_PER_DEG = 111.2
_MILES_PER_KM = 0.621371
_KNOTS_TO_MPH = 1.15078

_COMPASS_8 = (
    "north",
    "northeast",
    "east",
    "southeast",
    "south",
    "southwest",
    "west",
    "northwest",
)


def bearing_to_compass(deg: float) -> str:
    """Map a 0-360 degree bearing to an 8-point compass name."""
    idx = int((deg + 22.5) / 45.0) % 8
    return _COMPASS_8[idx]


def classify_intensity(dbz: float) -> str:
    """Map radar reflectivity (dBZ) to a natural spoken intensity description."""
    # Intensity only: "severe" is for hail or rotation (_hail_note), not dBZ —
    # every ordinary thunderstorm core passes 54.
    if dbz < 20:
        return "light drizzle"
    if dbz < 30:
        return "light rain"
    if dbz < 40:
        return "moderate rain"
    if dbz < 50:
        return "heavy rain"
    return "very heavy rain"


@dataclass
class StormCell:
    lat: float
    lon: float
    dbz: float
    speed_mph: float
    heading_deg: float  # direction the cell is moving TOWARD (0-360)
    hail_prob: int = 0  # percentage
    severe_hail_prob: int = 0
    rotation: bool = False
    distance_mi: float = 0.0
    bearing_deg: float = 0.0  # bearing FROM home TO cell
    is_approaching: bool = False
    eta_minutes: float | None = None
    closest_dist_mi: float = 0.0
    pass_bearing: float | None = None  # direction from home at closest approach
    will_hit: bool = False


@dataclass
class RadarAssessment:
    cells: list[StormCell] = field(default_factory=list)
    overhead: StormCell | None = None
    will_hit: list[StormCell] = field(default_factory=list)
    approaching: list[StormCell] = field(default_factory=list)
    closest: StormCell | None = None
    strongest: StormCell | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    stale: bool = False
    scan_radius_mi: float = _DEFAULT_SCAN_RADIUS_MI
    grid: RainGrid | None = None   # the mosaic at the house; None if unavailable


def calculate_cell_trajectory(
    home_lat: float,
    home_lon: float,
    cell_lat: float,
    cell_lon: float,
    speed_mph: float,
    heading_deg: float,
    hit_tolerance_mi: float = _HIT_TOLERANCE_MI,
) -> dict:
    """Calculate distance, bearing, approach vector, and ETA from home to a moving cell."""
    dlat = cell_lat - home_lat
    dlon = cell_lon - home_lon
    mid_lat = math.radians((cell_lat + home_lat) / 2.0)

    # 1 deg lat ~ 69.17 miles, 1 deg lon ~ 69.17 * cos(mid_lat)
    x = dlon * 69.17 * math.cos(mid_lat)  # miles east
    y = dlat * 69.17  # miles north
    dist = math.hypot(x, y)
    bearing = (math.degrees(math.atan2(x, y)) + 360.0) % 360.0

    rad = math.radians(heading_deg)
    vx = speed_mph * math.sin(rad)
    vy = speed_mph * math.cos(rad)
    v2 = vx * vx + vy * vy

    is_approaching = False
    eta_min = None
    closest_dist = dist
    pass_bearing = None
    will_hit = False

    # If cell is moving at least 2 mph, evaluate approach vector
    if v2 >= 4.0:
        # t_min (hours) = - (x * vx + y * vy) / v^2
        t_min = -(x * vx + y * vy) / v2
        if t_min > 0:
            is_approaching = True
            eta_min = t_min * 60.0
            x_min = x + vx * t_min
            y_min = y + vy * t_min
            closest_dist = math.hypot(x_min, y_min)
            pass_bearing = (math.degrees(math.atan2(x_min, y_min)) + 360.0) % 360.0
            if closest_dist <= hit_tolerance_mi:
                will_hit = True

    return {
        "dist": dist,
        "bearing": bearing,
        "is_approaching": is_approaching,
        "eta_min": eta_min,
        "closest_dist": closest_dist,
        "pass_bearing": pass_bearing,
        "will_hit": will_hit,
    }


def parse_nexrad_geojson(
    data: dict,
    home_lat: float,
    home_lon: float,
    scan_radius_mi: float = _DEFAULT_SCAN_RADIUS_MI,
    hit_tolerance_mi: float = _HIT_TOLERANCE_MI,
    now: datetime | None = None,
) -> RadarAssessment:
    """Parse IEM NEXRAD attribute GeoJSON into a structured RadarAssessment."""
    now = now or datetime.now(UTC)
    features = data.get("features", [])
    if not isinstance(features, list):
        return RadarAssessment(scan_radius_mi=scan_radius_mi)

    raw_cells = []
    for f in features:
        try:
            props = f["properties"]
            coords = f["geometry"]["coordinates"]
            lon, lat = float(coords[0]), float(coords[1])
            valid_str = str(props.get("valid", "")).replace("Z", "+00:00")
            valid = datetime.fromisoformat(valid_str)
            if (now - valid).total_seconds() > _MAX_STORM_AGE_S:
                continue

            drct = float(props.get("drct") or 0)
            heading = (drct + 180.0) % 360.0  # meteorological convention: from -> toward
            knots = float(props.get("sknt") or 0)
            speed_mph = knots * _KNOTS_TO_MPH
            dbz = float(props.get("max_dbz") or 0)
            poh = int(props.get("poh") or 0)
            posh = int(props.get("posh") or 0)
            meso = str(props.get("meso") or "NONE") != "NONE" or str(props.get("tvs") or "NONE") != "NONE"
            raw_cells.append((lat, lon, dbz, speed_mph, heading, poh, posh, meso))
        except (KeyError, TypeError, ValueError):
            continue

    # Deduplicate overlapping radar detections of the same storm (strongest first)
    raw_cells.sort(key=lambda c: c[2], reverse=True)
    deduped = []
    for lat, lon, dbz, speed_mph, heading, poh, posh, meso in raw_cells:
        coslat = math.cos(math.radians(lat))
        if any(
            math.hypot((lon - dlon) * coslat, lat - dlat) * 69.17 < _DEDUPE_MI
            for dlat, dlon, _, _, _, _, _, _ in deduped
        ):
            continue
        deduped.append((lat, lon, dbz, speed_mph, heading, poh, posh, meso))

    cells: list[StormCell] = []
    overhead: StormCell | None = None
    will_hit: list[StormCell] = []
    approaching: list[StormCell] = []

    for lat, lon, dbz, speed_mph, heading, poh, posh, meso in deduped:
        metrics = calculate_cell_trajectory(
            home_lat, home_lon, lat, lon, speed_mph, heading, hit_tolerance_mi
        )
        if metrics["dist"] > scan_radius_mi:
            continue

        cell = StormCell(
            lat=lat,
            lon=lon,
            dbz=dbz,
            speed_mph=speed_mph,
            heading_deg=heading,
            hail_prob=poh,
            severe_hail_prob=posh,
            rotation=meso,
            distance_mi=metrics["dist"],
            bearing_deg=metrics["bearing"],
            is_approaching=metrics["is_approaching"],
            eta_minutes=metrics["eta_min"],
            closest_dist_mi=metrics["closest_dist"],
            pass_bearing=metrics["pass_bearing"],
            will_hit=metrics["will_hit"],
        )
        cells.append(cell)

        if cell.distance_mi <= _OVERHEAD_RADIUS_MI:
            if overhead is None or cell.dbz > overhead.dbz:
                overhead = cell
        elif cell.will_hit:
            will_hit.append(cell)
        elif cell.is_approaching:
            approaching.append(cell)

    # Sort candidates
    will_hit.sort(key=lambda c: c.eta_minutes if c.eta_minutes is not None else 999)
    approaching.sort(key=lambda c: c.closest_dist_mi)
    closest = min(cells, key=lambda c: c.distance_mi) if cells else None
    strongest = max(cells, key=lambda c: c.dbz) if cells else None

    return RadarAssessment(
        cells=cells,
        overhead=overhead,
        will_hit=will_hit,
        approaching=approaching,
        closest=closest,
        strongest=strongest,
        timestamp=now,
        scan_radius_mi=scan_radius_mi,
    )


def _fmt_eta(eta_minutes: float | None) -> str:
    """Format minutes into concise spoken ETA."""
    if eta_minutes is None:
        return "shortly"
    if eta_minutes < 6:
        return "in the next few minutes"
    rounded = max(5, round(eta_minutes / 5.0) * 5)
    return f"in about {rounded} minutes"


# ── The radar picture at the house ──────────────────────────────────────────
# The storm-cell feed above only lists cells the radar tracks (thunderstorms);
# steady rain never shows up there, and a cell's centre is rarely right over
# the house even while it rains on it. So "is it raining / when does it get
# here" reads the mosaic itself: IEM's NEXRAD base-reflectivity composite,
# fetched through its WMS at the composite's own 0.005° grid so every pixel is
# an exact palette colour, decoded back to dBZ. Frames 5 and 10 minutes back
# give the motion of the rain field (phase correlation, the median of three
# pairs: banded storms can fool one pair into a neighbouring band — 62 mph
# against 32-34 on 2026-12-03); the tracked cells' motion stands in when
# there's too little rain to correlate.

_WMS_URL = "https://mesonet.agron.iastate.edu/cgi-bin/wms/nexrad/n0q-t.cgi"
_VALID_URL = "https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0q_0.json"
_RES_DEG = 0.005            # the composite's grid; origin -126 W, 50 N
_GRID_RADIUS_MI = 45.0      # frame half-width (scan radius + room to look upstream)
_RAIN_DBZ = 20.0            # light rain and up (below is drizzle, virga, clutter)
_HERE_MI = 1.0              # "raining here": rain within this of the house
_HERE_SHARE = 0.2           # ...over at least this share of that circle
_LANE_MI = 1.5              # rain passing within this of the house hits it
_HORIZON_MIN = 90           # beyond this an ETA is a guess
_MOTION_GAP_MIN = 10        # motion from frames -10, -5 and 0 min (three pairs)
_STOP_GAP_MIN = 8           # a dry gap this long in the lane ends the rain
_MIN_MOTION_PX = 60         # rain pixels needed to trust the correlation

# n0q palette, index i = (i * 0.5 - 32) dBZ. From the composite's own PNG.
_PALETTE_HEX = (
    "00000085718f85728f86738d87758b87768b887789897987897a878a7b858b7d848b7e848c7f828d81808d82808e837e"
    "8f847c8f857c90877b918879918979928b77938d759691539894579b975b9d9a60a09d64a3a068a5a36da8a671aaa976"
    "adac7ab0af7eb2b283b7b88cbabb90bdbe94bfc199c2c49dc4c7a2c7caa6cacdaaccd0afd2d4b4cfd2b4c9ccb4c6c9b4"
    "c3c7b4c0c4b4bdc1b4b9beb4b6bbb4b3b9b4b0b6b4adb3b4aab0b4a4abb4a0a8b49da5b49aa2b497a0b4949db4919ab4"
    "949bb59098b48c95b38892b2808cb07c89af7886ae7483ac7080ab6c7daa6779a96376a85f73a75b70a6576da44f67a2"
    "4b64a14761a0435e9f415b9e4361a24568a6486faa4a76ae4d7db24f84b6518bbb5699c3599fc75ba6cb5eadcf60b4d4"
    "62bbd865c2dc67c9e06ad0e46fd6e868d6d759d6b352d6a24bd69043d67e3cd66d35d65b11d51811d11710cd1710c816"
    "10c4160fbc150fb7140eb3140eaf130eab130da6120da2120d9e110c99110c95100c91100b880f0b840e0a800e0a7c0d"
    "0a770d09730c096f0c096b0b08660b08620a095e09327308467d085b88076f9207849d0698a806adb205c1bd05d6c704"
    "ead204ffe200ffd800ffd300ffce00ffc900ffc400ffc000ffbb00ffb600ffb100ffac00ffa700ffa200ff9900ff9400"
    "ff8f00ff8a00ff8500ff8000ff0000f80000f10000ea0000e30000d50000cd0000c60000bf0000b80000b10000aa0000"
    "a300009b00009400008d00007f0000780000710000fffffffff5ffffeaffffdfffffd4ffffc9ffffbeffffb3ffff9dff"
    "ff92ffff75fffc6bfdf960faf656f7f34bf4f040f1ed36efea2bece720e9e10be3b200ffac00fca400f79b00f49300ef"
    "8800ea8300e87900e27200dd6900db05ecf005ebf005eaf005dde005dce005dbe005cdd005ccd004bdc004bcc004bbc0"
    "04aeb004adb0049ea0049da0049ca0038e90038d90038c90037e80037d80036f70036e70036d70025f60025e60024f50"
    "024e50024d50023f40023e40023d40013030012f30012020011f20011e203a67b53a66b53a65b53a64b53a63b53a62b5"
)


@dataclass
class GridFrame:
    """One decoded mosaic frame: dBZ per pixel (0 where no echo), north-up."""
    dbz: object                 # numpy float32 array (rows south, cols east)
    west: float
    north: float
    valid: datetime


@dataclass
class RainGrid:
    valid: datetime
    raining_here: bool = False
    here_dbz: float = 0.0
    nearest_mi: float | None = None        # nearest rain within the scan radius
    nearest_bearing: float | None = None   # from the house
    nearest_dbz: float = 0.0
    motion: tuple[float, float] | None = None   # (mph, heading toward), None unknown
    arrival_min: float | None = None       # rain reaching the house, minutes
    arrival_dbz: float = 0.0
    arrival_mi: float | None = None
    arrival_from: float | None = None      # bearing from the house it comes from
    stop_min: float | None = None          # raining here: minutes till the lane runs dry
    stop_open: bool = False                # lane runs off the frame: at least the horizon


def _palette_lookup():
    import numpy as np
    pal = bytes.fromhex(_PALETTE_HEX)
    keys = np.array([(pal[i * 3] << 16) | (pal[i * 3 + 1] << 8) | pal[i * 3 + 2]
                     for i in range(len(pal) // 3)], dtype=np.int64)
    order = np.argsort(keys)
    return keys[order], (order * 0.5 - 32.0).astype(np.float32)


_PAL = None


def decode_dbz(rgba):
    """RGBA uint8 array (H, W, 4) of n0q palette colours → dBZ (0 = no echo)."""
    import numpy as np
    global _PAL
    if _PAL is None:
        _PAL = _palette_lookup()
    keys, vals = _PAL
    rgb = ((rgba[..., 0].astype(np.int64) << 16) | (rgba[..., 1].astype(np.int64) << 8)
           | rgba[..., 2].astype(np.int64))
    idx = np.clip(np.searchsorted(keys, rgb), 0, len(keys) - 1)
    hit = (keys[idx] == rgb) & (rgba[..., 3] > 0)
    return np.where(hit, vals[idx], 0.0).astype(np.float32)


def _rain_mask(dbz):
    """Rain pixels with at least 3 rainy neighbours, so speckle doesn't count."""
    import numpy as np
    m = (dbz >= _RAIN_DBZ).astype(np.int8)
    p = np.pad(m, 1)
    h, w = m.shape
    n = sum(p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w] for dy in (-1, 0, 1) for dx in (-1, 0, 1))
    return (m == 1) & (n >= 4)


def estimate_motion(prev, cur, minutes: float, lat: float) -> tuple[float, float] | None:
    """(mph, heading toward) of the rain field between two frames, by phase
    correlation; None when there's too little rain or no clear peak."""
    import numpy as np
    a = np.where(_rain_mask(cur), cur - _RAIN_DBZ + 5, 0)
    b = np.where(_rain_mask(prev), prev - _RAIN_DBZ + 5, 0)
    if (a > 0).sum() < _MIN_MOTION_PX or (b > 0).sum() < _MIN_MOTION_PX:
        return None
    h, w = a.shape
    win = np.outer(np.hanning(h), np.hanning(w))
    fa, fb = np.fft.fft2(a * win), np.fft.fft2(b * win)
    r = fa * np.conj(fb)
    r /= np.abs(r) + 1e-9
    corr = np.real(np.fft.ifft2(r))
    py, px = np.unravel_index(int(np.argmax(corr)), corr.shape)
    peak = corr[py, px]
    if peak < corr.mean() + 6 * corr.std():
        return None
    py = py - h if py > h // 2 else py
    px = px - w if px > w // 2 else px
    mi_y = _RES_DEG * 69.17
    mi_x = mi_y * math.cos(math.radians(lat))
    vx = px * mi_x / minutes * 60.0          # east, mph
    vy = -py * mi_y / minutes * 60.0         # north (rows run south)
    speed = math.hypot(vx, vy)
    if speed > 80:
        return None
    return speed, (math.degrees(math.atan2(vx, vy)) + 360.0) % 360.0


def median_motion(estimates: list) -> tuple[float, float] | None:
    """Component-wise median of (mph, heading) estimates, Nones dropped."""
    vs = [(s * math.sin(math.radians(h)), s * math.cos(math.radians(h))) for s, h in
          (e for e in estimates if e is not None)]
    if not vs:
        return None
    xs, ys = sorted(v[0] for v in vs), sorted(v[1] for v in vs)
    mid = len(vs) // 2
    vx = xs[mid] if len(vs) % 2 else (xs[mid - 1] + xs[mid]) / 2
    vy = ys[mid] if len(vs) % 2 else (ys[mid - 1] + ys[mid]) / 2
    return math.hypot(vx, vy), (math.degrees(math.atan2(vx, vy)) + 360.0) % 360.0


def assess_grid(frame: GridFrame, lat: float, lon: float,
                motion: tuple[float, float] | None,
                scan_radius_mi: float = _DEFAULT_SCAN_RADIUS_MI) -> RainGrid:
    """What the mosaic says about the house: raining now, nearest rain, and —
    given the field's motion — when rain arrives or stops."""
    import numpy as np
    dbz = frame.dbz
    h, w = dbz.shape
    lats = frame.north - (np.arange(h) + 0.5) * _RES_DEG
    lons = frame.west + (np.arange(w) + 0.5) * _RES_DEG
    y = ((lats - lat) * 69.17)[:, None] * np.ones((1, w))
    x = ((lons - lon) * 69.17 * math.cos(math.radians(lat)))[None, :] * np.ones((h, 1))
    dist = np.hypot(x, y)
    rain = _rain_mask(dbz)
    g = RainGrid(valid=frame.valid, motion=motion)

    here = dist <= _HERE_MI
    wet_here = rain & here
    if here.any() and wet_here.sum() >= _HERE_SHARE * here.sum():
        g.raining_here = True
        g.here_dbz = float(np.percentile(dbz[wet_here], 75))

    near = rain & (dist <= scan_radius_mi)
    if near.any():
        i = int(np.argmin(np.where(near, dist, np.inf)))
        g.nearest_mi = float(dist.flat[i])
        g.nearest_bearing = (math.degrees(math.atan2(x.flat[i], y.flat[i])) + 360.0) % 360.0
        ring = near & (dist <= g.nearest_mi + 2.0)
        g.nearest_dbz = float(np.percentile(dbz[ring], 75))

    if motion is None or motion[0] < 2.0 or not rain.any():
        return g
    speed, heading = motion
    vx, vy = speed * math.sin(math.radians(heading)), speed * math.cos(math.radians(heading))
    t = -(x * vx + y * vy) / (speed * speed) * 60.0          # minutes to closest approach
    perp = np.abs(x * vy - y * vx) / speed
    lane = rain & (perp <= _LANE_MI)
    edge = dist >= _GRID_RADIUS_MI - 3

    if g.raining_here:
        ts = np.sort(t[lane & (t >= 0)])
        stop = 0.0
        for tt in ts:
            if tt - stop > _STOP_GAP_MIN:
                break
            stop = float(tt)
        else:
            g.stop_open = bool((lane & edge & (t >= 0)).any())
        g.stop_min = max(stop, 3.0)
        return g

    ahead = lane & (t > 0) & (t <= _HORIZON_MIN)
    if ahead.sum() < 4:
        return g
    order = np.argsort(t[ahead])
    k = order[min(2, len(order) - 1)]                  # third-nearest: not a stray pixel
    ta, xa, ya = t[ahead][k], x[ahead][k], y[ahead][k]
    g.arrival_min = float(ta)
    g.arrival_mi = float(math.hypot(xa, ya))
    g.arrival_from = (math.degrees(math.atan2(xa, ya)) + 360.0) % 360.0
    first = ahead & (t <= ta + 15)
    g.arrival_dbz = float(np.percentile(dbz[first], 75))
    return g


def cells_motion(cells: list[StormCell]) -> tuple[float, float] | None:
    """Mean motion of the tracked cells (moving ones), as a fallback steer."""
    moving = [c for c in cells if c.speed_mph >= 2]
    if len(moving) < 2:
        return None
    vx = sum(c.speed_mph * math.sin(math.radians(c.heading_deg)) for c in moving) / len(moving)
    vy = sum(c.speed_mph * math.cos(math.radians(c.heading_deg)) for c in moving) / len(moving)
    return math.hypot(vx, vy), (math.degrees(math.atan2(vx, vy)) + 360.0) % 360.0


def _hail_note(a: RadarAssessment) -> str:
    """'with possible hail' when a cell headed here (or overhead) looks severe."""
    for c in ([a.overhead] if a.overhead else []) + a.will_hit:
        if c.severe_hail_prob >= 30 or c.hail_prob >= 70 or c.rotation:
            return " with possible hail"
    return ""


def phrase_radar(assessment: RadarAssessment | None) -> str:
    """Generate a spoken, deterministic radar answer (<= 25 words)."""
    if assessment is None:
        return "I can't reach the radar service right now. Try again in a couple minutes."
    g = assessment.grid
    if g is not None:
        return _phrase_grid(assessment, g)

    # No mosaic: the tracked cells only.
    if assessment.overhead:
        c = assessment.overhead
        return f"{classify_intensity(c.dbz).capitalize()}{_hail_note(assessment)} is right over us."

    if assessment.will_hit:
        c = assessment.will_hit[0]
        return (f"Yes — {classify_intensity(c.dbz)}{_hail_note(assessment)} about "
                f"{max(1, round(c.distance_mi))} miles to the {bearing_to_compass(c.bearing_deg)} "
                f"is moving {bearing_to_compass(c.heading_deg)}. It should reach us {_fmt_eta(c.eta_minutes)}.")

    if assessment.approaching:
        c = assessment.approaching[0]
        pass_dir = bearing_to_compass(c.pass_bearing) if c.pass_bearing is not None else "by"
        return (f"There's {classify_intensity(c.dbz)} about {max(1, round(c.distance_mi))} miles "
                f"{bearing_to_compass(c.bearing_deg)}, but it should pass about "
                f"{max(1, round(c.closest_dist_mi))} miles {pass_dir} of us.")

    if assessment.closest:
        c = assessment.closest
        where = f"about {max(1, round(c.distance_mi))} miles to the {bearing_to_compass(c.bearing_deg)}"
        if c.speed_mph < 2:
            return f"There's {classify_intensity(c.dbz)} {where}, but it isn't moving toward us."
        return f"There's {classify_intensity(c.dbz)} {where}, but it's tracking away from us."

    radius = round(assessment.scan_radius_mi)
    return f"Radar is clear within {radius} miles — no rain nearby or heading our way."


_ELSEWHERE = (("reach us", "get there"), ("toward us", "toward it"), ("our way", "that way"),
              ("over us", "over it"), ("of us", "of it"), ("from us", "from it"),
              ("falling here", "falling there"), ("raining here", "raining there"))


def for_elsewhere(text: str) -> str:
    """Home wording ("should reach us") for a place asked about by name."""
    for home, away in _ELSEWHERE:
        text = text.replace(home, away)
    return text


def _phrase_grid(a: RadarAssessment, g: RainGrid) -> str:
    if g.raining_here:
        s = f"{classify_intensity(g.here_dbz).capitalize()}{_hail_note(a)} is falling here right now."
        if g.stop_open:
            return s + " There's more behind it, so it'll keep going a while."
        if g.stop_min is not None:
            return s + f" It should let up {_fmt_eta(g.stop_min)}."
        return s
    if g.arrival_min is not None:
        return (f"Yes — {classify_intensity(g.arrival_dbz)}{_hail_note(a)} about "
                f"{max(1, round(g.arrival_mi or 0))} miles to the {bearing_to_compass(g.arrival_from or 0)} "
                f"should reach us {_fmt_eta(g.arrival_min)}.")
    if g.nearest_mi is not None:
        where = (f"There's {classify_intensity(g.nearest_dbz)} about {max(1, round(g.nearest_mi))} miles "
                 f"to the {bearing_to_compass(g.nearest_bearing or 0)}")
        if g.motion is None:
            return where + ", but I can't tell which way it's moving."
        if g.motion[0] < 2:
            return where + ", but it isn't moving toward us."
        return where + f", moving {bearing_to_compass(g.motion[1])}. It isn't headed our way for now."
    radius = round(a.scan_radius_mi)
    return f"Radar is clear within {radius} miles — no rain nearby or heading our way."


class RainWatch:
    """When to say rain is coming, unprompted. Fed one RainGrid per new radar
    frame; returns a sentence to speak, or None.

    - Heads-up once rain is due within lead_min on two frames in a row (one
      frame can be a blip). Backtest 2026-12-03 (scattered showers, 621
      points, one frame): 78% of arrivals warned, 29% false alarms, ETA
      ~5 min early; a wider lane or a stronger-rain gate both did worse.
    - "It's started raining" if rain arrives with no heads-up (popped up
      overhead), and the frame before was dry.
    - Then quiet until it has been dry, with nothing due, for quiet_min.
    """

    def __init__(self, lead_min: float = 30, quiet_min: float = 45):
        self.lead_min = lead_min
        self.quiet_min = quiet_min
        self.announced = False
        self._due_frames = 0
        self._dry_since: float | None = None
        self._was_dry: bool | None = None      # unknown until the first frame

    def step(self, g: RainGrid, now_ts: float) -> str | None:
        due = g.arrival_min is not None and g.arrival_min <= self.lead_min
        busy = g.raining_here or (g.arrival_min is not None and g.arrival_min <= self.lead_min + 15)
        self._dry_since = None if busy else (self._dry_since or now_ts)
        if self.announced and self._dry_since and now_ts - self._dry_since >= self.quiet_min * 60:
            self.announced = False
        was_dry, self._was_dry = self._was_dry, not g.raining_here
        self._due_frames = self._due_frames + 1 if due else 0
        if self.announced:
            return None
        if g.raining_here:
            if was_dry:
                self.announced = True
                return f"It's started raining — {classify_intensity(g.here_dbz)} here now."
            return None
        if self._due_frames >= 2:
            self.announced = True
            return (f"Heads up — {classify_intensity(g.arrival_dbz)} is coming in from the "
                    f"{bearing_to_compass(g.arrival_from or 0)}, about {_fmt_eta(g.arrival_min).removeprefix('in ')} out.")
        return None


class RadarProvider:
    """Fetches and caches the radar assessment per location: the mosaic at the
    house (RainGrid) plus the tracked storm cells. Frames are fetched only when
    IEM publishes a new one (every ~5 min) and kept for the motion pair."""

    def __init__(
        self,
        home_lat: float | None = None,
        home_lon: float | None = None,
        ttl_seconds: int = 300,
        timeout_seconds: int | None = None,
    ):
        self.home_lat = home_lat if home_lat is not None else settings.WEATHER_HOME_LAT
        self.home_lon = home_lon if home_lon is not None else settings.WEATHER_HOME_LON
        self.ttl = ttl_seconds
        self.timeout = timeout_seconds or settings.WEATHER_TIMEOUT
        self._cache: dict[tuple, tuple[RadarAssessment, float]] = {}
        self._frames: dict[tuple, GridFrame] = {}      # (bbox key, valid) -> frame
        self._lock = threading.Lock()
        self._inflight: set[tuple] = set()

    @staticmethod
    def _key(lat: float, lon: float) -> tuple:
        return (round(lat, 2), round(lon, 2))

    def get(
        self,
        lat: float | None = None,
        lon: float | None = None,
        scan_radius_mi: float = _DEFAULT_SCAN_RADIUS_MI,
    ) -> RadarAssessment | None:
        """Get radar assessment for the given location (defaults to home)."""
        lat = lat if lat is not None else self.home_lat
        lon = lon if lon is not None else self.home_lon
        key = self._key(lat, lon)
        now = time.time()
        with self._lock:
            hit = self._cache.get(key)
        if hit:
            assessment, fetched_at = hit
            if now - fetched_at < self.ttl:
                return assessment
            if netstatus.online():
                threading.Thread(target=self._refresh_safe, args=(lat, lon, scan_radius_mi),
                                 daemon=True).start()
            assessment.stale = now - fetched_at >= self.ttl * 4
            return assessment
        return self._fetch(lat, lon, scan_radius_mi) if netstatus.online() else None

    def refresh(self) -> RadarAssessment | None:
        """Blocking fetch for home: the rain watcher's poll, which keeps voice
        answers warm too. Asks IEM for the newest frame time first (a few
        hundred bytes) and refetches only when there's a new frame."""
        key = self._key(self.home_lat, self.home_lon)
        try:
            valid = self._latest_valid()
        except Exception as e:
            log.debug("Radar mosaic time failed: %s", e)
            valid = None
        with self._lock:
            hit = self._cache.get(key)
            if hit and valid and hit[0].grid and hit[0].grid.valid == valid:
                self._cache[key] = (hit[0], time.time())     # still the newest
                return hit[0]
        return self._fetch(self.home_lat, self.home_lon, _DEFAULT_SCAN_RADIUS_MI, valid)

    def prewarm(self) -> None:
        """Warm up the cache on boot or scheduled refresh."""
        self.get()

    def _refresh_safe(self, lat: float, lon: float, radius: float) -> None:
        key = self._key(lat, lon)
        with self._lock:
            if key in self._inflight:
                return
            self._inflight.add(key)
        try:
            self._fetch(lat, lon, radius)
        finally:
            with self._lock:
                self._inflight.discard(key)

    def _get_json(self, url: str):
        req = urllib.request.Request(url, headers={
            "User-Agent": "Antigua/1.0 (Voice Assistant; Home Server)",
            "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _fetch_cells(self, lat: float, lon: float, radius: float) -> RadarAssessment:
        return parse_nexrad_geojson(self._get_json(_STORMS_URL), lat, lon, scan_radius_mi=radius)

    def _frame(self, bbox: tuple, valid: datetime) -> GridFrame | None:
        """The mosaic for bbox at valid, from memory or IEM's WMS-T."""
        import io

        import numpy as np
        from PIL import Image
        key = (bbox, valid)
        with self._lock:
            if key in self._frames:
                return self._frames[key]
        west, south, cols, rows = bbox
        params = {
            "SERVICE": "WMS", "VERSION": "1.1.1", "REQUEST": "GetMap",
            "LAYERS": "nexrad-n0q-wmst", "SRS": "EPSG:4326", "FORMAT": "image/png",
            "TRANSPARENT": "true", "WIDTH": cols, "HEIGHT": rows,
            "BBOX": f"{west:.3f},{south:.3f},{west + cols * _RES_DEG:.3f},{south + rows * _RES_DEG:.3f}",
            "TIME": valid.strftime("%Y-%m-%dT%H:%M:00Z"),
        }
        req = urllib.request.Request(f"{_WMS_URL}?{urllib.parse.urlencode(params)}",
                                     headers={"User-Agent": "Antigua/1.0 (Voice Assistant; Home Server)"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            if not resp.headers.get("Content-Type", "").startswith("image/png"):
                return None
            img = Image.open(io.BytesIO(resp.read())).convert("RGBA")
        frame = GridFrame(decode_dbz(np.asarray(img)), west, south + rows * _RES_DEG, valid)
        with self._lock:
            self._frames[key] = frame
            for k in sorted(self._frames, key=lambda k: k[1])[:-8]:   # a few per place
                del self._frames[k]
        return frame

    @staticmethod
    def _bbox(lat: float, lon: float) -> tuple:
        """A frame centred on lat/lon, snapped to the composite's pixel grid."""
        half_lat = _GRID_RADIUS_MI / 69.17
        half_lon = half_lat / math.cos(math.radians(lat))
        west = -126.0 + math.floor((lon - half_lon + 126.0) / _RES_DEG) * _RES_DEG
        south = 50.0 - math.ceil((50.0 - (lat - half_lat)) / _RES_DEG) * _RES_DEG
        return (round(west, 3), round(south, 3),
                int(round(2 * half_lon / _RES_DEG)), int(round(2 * half_lat / _RES_DEG)))

    def _latest_valid(self) -> datetime:
        return datetime.fromisoformat(self._get_json(_VALID_URL)["meta"]["valid"].replace("Z", "+00:00"))

    def _fetch_grid(self, lat: float, lon: float, radius: float,
                    valid: datetime | None = None) -> RainGrid | None:
        try:
            from datetime import timedelta
            valid = valid or self._latest_valid()
            if (datetime.now(UTC) - valid).total_seconds() > _MAX_STORM_AGE_S:
                log.info("Radar mosaic is stale (%s); skipping it", valid)
                return None
            bbox = self._bbox(lat, lon)
            cur = self._frame(bbox, valid)
            if cur is None:
                return None
            frames = {0: cur}
            half = _MOTION_GAP_MIN // 2
            for back in (half, _MOTION_GAP_MIN):
                try:
                    f = self._frame(bbox, valid - timedelta(minutes=back))
                    if f is not None:
                        frames[back] = f
                except Exception as e:
                    log.debug("Radar motion frame failed: %s", e)
            pairs = [(a, b) for a, b in ((_MOTION_GAP_MIN, half), (half, 0), (_MOTION_GAP_MIN, 0))
                     if a in frames and b in frames]
            motion = median_motion([estimate_motion(frames[a].dbz, frames[b].dbz, a - b, lat)
                                    for a, b in pairs])
            return assess_grid(cur, lat, lon, motion, radius)
        except Exception as e:
            log.debug("Radar mosaic failed: %s", e)
            return None

    def _fetch(self, lat: float, lon: float, radius: float,
               valid: datetime | None = None) -> RadarAssessment | None:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as ex:
            cells_f = ex.submit(self._fetch_cells, lat, lon, radius)
            grid_f = ex.submit(self._fetch_grid, lat, lon, radius, valid)
            try:
                assessment = cells_f.result()
            except Exception as e:
                log.debug("Failed to fetch NEXRAD radar attributes: %s", e)
                assessment = None
            grid = grid_f.result()
        # Too little rain to correlate: steer by the tracked cells instead.
        if grid is not None and grid.motion is None and assessment is not None and grid.nearest_mi is not None:
            motion = cells_motion(assessment.cells)
            if motion is not None:
                grid = _reassess(self, grid, lat, lon, motion, radius)
        if assessment is None and grid is None:
            return None
        if assessment is None:
            assessment = RadarAssessment(scan_radius_mi=radius)
        assessment.grid = grid
        with self._lock:
            self._cache[self._key(lat, lon)] = (assessment, time.time())
            if len(self._cache) > 16:
                oldest = min(self._cache, key=lambda k: self._cache[k][1])
                del self._cache[oldest]
        return assessment


def _reassess(provider: RadarProvider, grid: RainGrid, lat: float, lon: float,
              motion: tuple[float, float], radius: float) -> RainGrid:
    """Redo the arrival maths with the cells' motion, on the frame already held."""
    with provider._lock:
        frame = provider._frames.get((provider._bbox(lat, lon), grid.valid))
    return assess_grid(frame, lat, lon, motion, radius) if frame is not None else grid
