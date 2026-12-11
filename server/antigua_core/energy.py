"""What Antigua's questions cost in electricity, measured live on this server.

A sampler reads the CPU package energy counter (RAPL) and the GPU's power
(amdgpu hwmon) four times a second into a short ring buffer. When a turn
finishes (turn_timing), its energy is everything the server drew from the
turn's start until a few seconds after it ended (the GPU settles slowly),
minus the server's typical draw just before the turn, so other work on the
box isn't billed to the question. CPU + GPU are scaled by wall_factor for
the parts nothing measures (memory, drives, fans, power-supply loss).

Each turn appends {ts, joules, route} to data/energy_log.jsonl; never what
was said. Text QA turns (/pipeline_text) are logged with "qa" and left out of
every answer. Spoken answers talk about the server only, in plain words.
"""

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from . import settings

log = logging.getLogger("antigua_core")

SAMPLE_S = 0.25
TAIL_S = 4.0          # the GPU's clocks and averaged power reading settle after the work
BASELINE_S = 120.0    # "before" window for the idle draw (_baseline_watts)
BULB_W = 10           # "a 10-watt LED bulb" — the comparison people can picture

_buf: deque = deque(maxlen=int(300 / SAMPLE_S))   # (t, cpu_joules_total, gpu_joules_total)
_lock = threading.Lock()
_thread = None
_starts: deque = deque(maxlen=50)   # recent turn start times, to end a turn's tail at the next turn


def on_turn_started(t0_mono: float):
    _starts.append(t0_mono)


def _rapl_zones() -> list[Path]:
    # package-N only: on some boxes intel-rapl:1 is "psys", which already includes the package.
    return [p for p in Path("/sys/class/powercap").glob("intel-rapl:[0-9]")
            if (p / "name").exists() and (p / "name").read_text().startswith("package")]


def _gpu_power_files() -> list[Path]:
    out = []
    for h in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (h / "name").read_text().strip() != "amdgpu":
                continue
        except OSError:
            continue
        f = next((h / n for n in ("power1_average", "power1_input") if (h / n).exists()), None)
        if f:
            out.append(f)
    return out


def _read_int(p: Path) -> int | None:
    try:
        return int(p.read_text())
    except (OSError, ValueError):
        return None


def available() -> bool:
    return _thread is not None and _thread.is_alive()


def start() -> bool:
    """Start the sampler. False when this box has nothing to read (or no access)."""
    global _thread
    zones, gpus = _rapl_zones(), _gpu_power_files()
    zones = [z for z in zones if _read_int(z / "energy_uj") is not None]
    if not zones and not gpus:
        log.info("Energy: no readable power sensors; per-question energy is off")
        return False

    def run():
        wrap = {z: _read_int(z / "max_energy_range_uj") or 2**32 for z in zones}
        last = {z: _read_int(z / "energy_uj") for z in zones}
        cpu = gpu = 0.0
        t_prev = time.monotonic()
        while True:
            time.sleep(SAMPLE_S)
            t = time.monotonic()
            for z in zones:
                e = _read_int(z / "energy_uj")
                if e is not None and last[z] is not None:
                    cpu += ((e - last[z]) % wrap[z]) / 1e6
                last[z] = e
            gpu += sum((_read_int(f) or 0) for f in gpus) / 1e6 * (t - t_prev)
            t_prev = t
            with _lock:
                _buf.append((t, cpu, gpu))

    _thread = threading.Thread(target=run, daemon=True, name="energy-sampler")
    _thread.start()
    log.info("Energy: sampling %d CPU zone(s) and %d GPU(s)", len(zones), len(gpus))
    return True


def _joules_between(samples, t0, t1) -> float | None:
    """CPU+GPU joules drawn over [t0, t1], from the cumulative ring buffer,
    using the readings just outside the span so a 0.3 s turn still has two."""
    a = next((s for s in reversed(samples) if s[0] <= t0), None)
    b = next((s for s in samples if s[0] >= t1), None) or (samples[-1] if samples else None)
    if a is None or b is None or b[0] <= a[0]:
        return None
    return (b[1] - a[1]) + (b[2] - a[2])


def _span(samples, t0, t1) -> float:
    """The time _joules_between actually covered, for the baseline subtraction."""
    a = next((s for s in reversed(samples) if s[0] <= t0), None)
    b = next((s for s in samples if s[0] >= t1), None) or (samples[-1] if samples else None)
    return (b[0] - a[0]) if a and b else 0.0


def _baseline_watts(samples, t0) -> float | None:
    """The server's idle draw before t0: a low percentile of 1-second power
    over the last BASELINE_S. Questions only ever add power, so the low end is
    idle even when the previous turn (a chat follow-up) ran right before."""
    before = [s for s in samples if t0 - BASELINE_S <= s[0] <= t0]
    step = max(1, int(round(1 / SAMPLE_S)))
    secs = before[::step]
    watts = sorted(((b[1] - a[1]) + (b[2] - a[2])) / (b[0] - a[0])
                   for a, b in zip(secs, secs[1:]) if b[0] > a[0])
    if len(watts) < 4:            # 4 s of history at least
        return None
    return watts[int(len(watts) * 0.2)]


def turn_joules(samples, t0, t1) -> float | None:
    """Wall-socket joules a turn added above the server's usual draw."""
    total, span = _joules_between(samples, t0, t1), _span(samples, t0, t1)
    base = _baseline_watts(samples, t0)
    if total is None or base is None:
        return None
    return max(0.0, total - base * span) * settings.ENERGY_WALL_FACTOR


def _log_path() -> Path:
    return settings.DATA_DIR / "energy_log.jsonl"


def on_turn_finished(t0_mono: float, t1_mono: float, route: str, qa: bool = False):
    """Called as a turn ends; measures once the tail has passed, off-thread."""
    if not available():
        return

    def finish():
        with _lock:
            samples = list(_buf)
        # The settle tail stops where the next turn starts (a chat follow-up).
        end = min([t1_mono + TAIL_S] + [t for t in list(_starts) if t1_mono < t < t1_mono + TAIL_S])
        j = turn_joules(samples, t0_mono, end)
        if j is None:
            return
        rec = {"ts": round(time.time() - (time.monotonic() - t1_mono), 1), "joules": round(j, 1),
               "route": route or "-"}
        if qa:
            rec["qa"] = True
        try:
            with _log_path().open("a") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError:
            log.warning("Energy: can't write %s", _log_path())
        log.info("Energy: %s turn %.0f J at the wall", route or "-", j)

    t = threading.Timer(TAIL_S + 2 * SAMPLE_S, finish)
    t.daemon = True
    t.start()


def records(since: float = 0.0) -> list[dict]:
    try:
        lines = _log_path().read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("ts", 0) >= since and not r.get("qa"):
            out.append(r)
    return out


# ── saying it ────────────────────────────────────────────────────────────────

def _bulb(joules: float) -> str:
    """"a 10-watt LED bulb running for 40 seconds" — energy people can picture."""
    s = joules / BULB_W
    if s < 90:
        span = f"{max(1, round(s))} second{'s' * (round(s) != 1)}"
    elif s < 55 * 60:
        span = f"{round(s / 60)} minutes"
    else:
        h = s / 3600
        span = ("about an hour" if h < 1.25 else "an hour and a half" if h < 2
                else f"{round(h)} hours" if h < 48 else f"{round(h / 24)} days")
    return f"a {BULB_W}-watt LED bulb running for {span}"


def _cost(joules: float, single: bool = True) -> str:
    """The price in words: "about 2 cents", "about a tenth of a cent", or for
    one tiny answer, how many like it make a penny."""
    cents = joules / 3.6e6 * settings.ENERGY_PRICE_PER_KWH * 100
    if cents >= 1.5:
        return f"about {round(cents)} cents"
    if cents >= 0.75:
        return "about a penny"
    for frac, words in ((1 / 2, "half"), (1 / 3, "a third"), (1 / 4, "a quarter"),
                        (1 / 5, "a fifth"), (1 / 10, "a tenth")):
        if cents >= frac * 0.8:
            return f"about {words} of a cent"
    if not single or cents <= 0:
        return "less than a tenth of a cent"
    n = int(1 / cents)
    n = int(round(n, -len(str(n)) + 2)) if n >= 100 else n   # two significant figures
    return f"a tiny fraction of a cent; about {n:,} answers like it would add up to a penny"


def _start_of(kind: str) -> float:
    now = datetime.now()
    d = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if kind == "month":
        d = d.replace(day=1)
    return d.timestamp()


def answer(kind: str, asked_at: float | None = None) -> str:
    """kind: "energy_last" / "energy_today" / "energy_month"."""
    if kind == "energy_last":
        asked_at = asked_at or time.time()
        prev = [r for r in records(asked_at - 3600) if r["ts"] < asked_at]
        if not prev:
            if not available():
                return "I can't measure power on this server."
            return "I haven't measured anything in the last hour."
        j = prev[-1]["joules"]
        return (f"That last one used about as much as {_bulb(j)}. "
                f"In money, that's {_cost(j)}.")
    span = "this month" if kind == "energy_month" else "today"
    rs = records(_start_of("month" if kind == "energy_month" else "day"))
    if not rs:
        return f"I haven't measured any questions {span} yet."
    j = sum(r["joules"] for r in rs)
    n = len(rs)
    what = "question" if n == 1 else "questions"
    return (f"{span.capitalize()}, {n} {what} used about as much as {_bulb(j)}. "
            f"That's {_cost(j, single=False)} in electricity.")
