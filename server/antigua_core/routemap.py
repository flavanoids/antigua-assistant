"""Static route map PNG for the phone route card (commute.send_directions).

Raster tiles (settings.COMMUTE_MAP_TILES: USGS National Map by default — public
domain, no key; tile.openstreetmap.org bars apps and CARTO wants a key; cached a week) under
the route line, with TranStar segments on it coloured by how much slower than
usual they are, and pins for home and the destination. Without Pillow, or with
no tiles reachable, it degrades: no Pillow = no map; no tiles = the route on a
plain background. Tile requests name only the map squares the route crosses.
"""

import hashlib
import io
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from . import settings

log = logging.getLogger("antigua_core")

W, H = 800, 520
PAD = 48
TILE = 256
MAX_ZOOM, MIN_ZOOM = 16, 3
SS = 2   # supersampling for the line work

ROUTE = (37, 99, 235)
GREEN, ORANGE, RED = (47, 158, 68), (240, 140, 0), (224, 49, 49)
_TILE_TTL = 7 * 86400


def _xy(lat: float, lon: float, z: int) -> tuple[float, float]:
    n = TILE * 2 ** z
    lat = max(-85.0511, min(85.0511, lat))
    s = math.sin(math.radians(lat))
    return (lon + 180) / 360 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def fit_zoom(points: list) -> int:
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    for z in range(MAX_ZOOM, MIN_ZOOM - 1, -1):
        x0, y0 = _xy(max(lats), min(lons), z)
        x1, y1 = _xy(min(lats), max(lons), z)
        if x1 - x0 <= W - 2 * PAD and y1 - y0 <= H - 2 * PAD:
            return z
    return MIN_ZOOM


def speed_color(pct_slower: float) -> tuple:
    return GREEN if pct_slower < 10 else ORANGE if pct_slower < 40 else RED


def _near_m(p, a, b) -> float:
    """Metres from p to segment a-b (flat earth; fine at city scale)."""
    k = math.cos(math.radians(p[0])) * 111320
    px, py = (p[1] - a[1]) * k, (p[0] - a[0]) * 110540
    bx, by = (b[1] - a[1]) * k, (b[0] - a[0]) * 110540
    t = max(0.0, min(1.0, (px * bx + py * by) / (bx * bx + by * by))) if bx or by else 0.0
    return math.hypot(px - t * bx, py - t * by)


def colored_runs(points: list, segments: list, near_m: float = 60) -> list:
    """[(route points, color)] for stretches of the route that run along a
    TranStar segment. Colours the route itself, so a segment longer than the
    stretch driven never paints road the trip doesn't take."""
    segs = [(s, speed_color(s.pct_slower)) for s, cov in segments if cov > 0 and len(s.points) >= 2]
    if not segs:
        return []
    runs, cur, cur_color = [], [], None
    for i in range(len(points) - 1):
        a, b = points[i], points[i + 1]
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        color = next((c for s, c in segs
                      if any(_near_m(mid, s.points[j], s.points[j + 1]) <= near_m
                             for j in range(len(s.points) - 1))), None)
        if color != cur_color and cur:
            if cur_color:
                runs.append((cur, cur_color))
            cur = []
        cur_color = color
        cur = cur or [a]
        cur.append(b)
    if cur and cur_color:
        runs.append((cur, cur_color))
    return runs


def _tile(session, z: int, x: int, y: int) -> bytes | None:
    n = 2 ** z
    if not 0 <= y < n:
        return None
    x %= n
    src = hashlib.sha1(settings.COMMUTE_MAP_TILES.encode()).hexdigest()[:8]
    path = settings.DATA_DIR / "map_tiles" / src / str(z) / str(x) / f"{y}.png"
    try:
        if time.time() - path.stat().st_mtime < _TILE_TTL:
            return path.read_bytes()
    except OSError:
        pass
    try:
        r = session.get(settings.COMMUTE_MAP_TILES.format(z=z, x=x, y=y), timeout=settings.COMMUTE_TIMEOUT)
        r.raise_for_status()
        if not r.headers.get("Content-Type", "image/").startswith("image/"):
            raise requests.RequestException("not an image")
    except requests.RequestException as e:
        log.debug("routemap: tile %s/%s/%s failed (%s)", z, x, y, type(e).__name__)
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    except OSError:
        pass
    return r.content


def render(points: list, segments: list | None = None, session=None) -> bytes | None:
    """PNG bytes; `points` [(lat, lon)] from home to the destination,
    `segments` [(transtar.Segment, coverage)]. None when it can't be drawn."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        log.info("routemap: Pillow not installed, no map")
        return None
    if len(points) < 2:
        return None
    z = fit_zoom(points)
    xs, ys = zip(*(_xy(la, lo, z) for la, lo in points))
    ox = (min(xs) + max(xs)) / 2 - W / 2
    oy = (min(ys) + max(ys)) / 2 - H / 2

    base = Image.new("RGB", (W, H), (236, 239, 243))
    tiles_ok = 0
    if settings.COMMUTE_MAP_TILES:
        session = session or requests.Session()
        session.headers.setdefault("User-Agent", "Antigua-home-assistant/1.0")
        cells = [(tx, ty) for tx in range(int(ox // TILE), int((ox + W) // TILE) + 1)
                 for ty in range(int(oy // TILE), int((oy + H) // TILE) + 1)]
        with ThreadPoolExecutor(4) as ex:
            for (tx, ty), data in zip(cells, ex.map(lambda c: _tile(session, z, *c), cells)):
                if not data:
                    continue
                try:
                    im = Image.open(io.BytesIO(data)).convert("RGB")
                except Exception:
                    continue
                base.paste(im, (round(tx * TILE - ox), round(ty * TILE - oy)))
                tiles_ok += 1
        if tiles_ok:
            # Wash the basemap out so the route reads first.
            base = Image.blend(base, Image.new("RGB", (W, H), (255, 255, 255)), 0.25)

    ink = Image.new("RGBA", (W * SS, H * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(ink)

    def px(la, lo):
        x, y = _xy(la, lo, z)
        return ((x - ox) * SS, (y - oy) * SS)

    line = [px(*p) for p in points]
    d.line(line, fill=(255, 255, 255, 255), width=11 * SS, joint="curve")
    d.line(line, fill=ROUTE + (255,), width=7 * SS, joint="curve")
    for run, color in colored_runs(points, segments or []):
        d.line([px(*p) for p in run], fill=color + (255,), width=7 * SS, joint="curve")

    def pin(xy, color, r=9):
        x, y = xy
        r *= SS
        d.ellipse((x - r - 3 * SS, y - r - 3 * SS, x + r + 3 * SS, y + r + 3 * SS), fill=(255, 255, 255, 255))
        d.ellipse((x - r, y - r, x + r, y + r), fill=color + (255,))

    pin(line[0], (55, 65, 81), 7)
    pin(line[-1], RED, 10)
    ink = ink.resize((W, H), Image.LANCZOS)
    out = base.convert("RGBA")
    out.alpha_composite(ink)

    if tiles_ok:
        txt = settings.COMMUTE_MAP_ATTRIBUTION
        try:
            font = ImageFont.load_default(size=13)
        except TypeError:
            font = ImageFont.load_default()
        dd = ImageDraw.Draw(out)
        x0, t, r, b = dd.textbbox((0, 0), txt, font=font)
        dd.rectangle((W - (r - x0) - 12, H - (b - t) - 10, W, H), fill=(255, 255, 255, 210))
        dd.text((W - (r - x0) - 6, H - (b - t) - 7), txt, fill=(60, 60, 60, 255), font=font)

    buf = io.BytesIO()
    # A 256-colour palette: a quarter of the bytes, no visible loss on a map.
    out.convert("RGB").quantize(256, method=Image.Quantize.FASTOCTREE).save(buf, "PNG", optimize=True)
    return buf.getvalue()
