#!/usr/bin/env python3
"""Write server/config/server.yaml from the example, with your answers filled in.

Edits the example line by line, so its comments survive. install.sh calls it;
you can too:

    server/scripts/setup_config.py --city "Portland, OR" --names "Sam,Ana" \
        --model qwen3.5:4b --broker localhost

--city is looked up with Open-Meteo's free geocoder (no key) for the weather
point. Without it the example's coordinates stay, and the weather is for there.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "server/config/server.example.yaml"
TARGET = Path(os.environ.get("ANTIGUA_CONFIG") or REPO / "server/config/server.yaml")
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"


def geocode(city: str) -> dict | None:
    """First Open-Meteo match for "City" or "City, Region": name, lat, lon, admin, country."""
    name, _, region = (part.strip() for part in city.partition(","))
    r = requests.get(GEOCODE, params={"name": name, "count": 10, "language": "en"}, timeout=10)
    r.raise_for_status()
    results = r.json().get("results") or []
    if region:
        want = region.lower()
        results = [
            p
            for p in results
            if want
            in {
                str(p.get("admin1", "")).lower(),
                str(p.get("country_code", "")).lower(),
                str(p.get("country", "")).lower(),
            }
            or str(p.get("admin1", "")).lower().startswith(want)
        ] or results
    return results[0] if results else None


def set_key(text: str, section: str, key: str, value: str) -> str:
    """Set `key:` inside the top-level `section:` block, keeping its comment."""
    out, inside, done = [], False, False
    for line in text.splitlines(keepends=True):
        if re.match(r"^[a-z_]+:", line):
            inside = line.startswith(f"{section}:")
        m = re.match(rf"^(\s+)(?:# )?{key}:(\s*)([^#\n]*?)(\s*#.*)?$", line.rstrip("\n"))
        if inside and not done and m:
            out.append(f"{m.group(1)}{key}:{m.group(2) or ' '}{value}{m.group(4) or ''}\n")
            done = True
        else:
            out.append(line)
    if not done:
        sys.exit(f"setup_config: no {section}.{key} in the example")
    return "".join(out)


def set_household(text: str, names: list[str]) -> str:
    """Replace the example household list with these names."""
    lines = text.splitlines(keepends=True)
    start = next(i for i, ln in enumerate(lines) if ln.startswith("household:"))
    end = start + 1
    while end < len(lines) and lines[end].startswith(("  -", "    ")):
        end += 1
    return "".join(lines[: start + 1] + [f"  - name: {n}\n" for n in names] + lines[end:])


def main() -> int:
    """Answers in, server.yaml out."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--city", help='home town for weather and search, e.g. "Austin, Texas"')
    ap.add_argument("--names", help="household first names, comma-separated")
    ap.add_argument("--model", help="Ollama model")
    ap.add_argument("--broker", help="MQTT broker the speaker listens on")
    ap.add_argument("--search", choices=("on", "off"), help="SearXNG web search")
    ap.add_argument(
        "--cpu-llm",
        action="store_true",
        help="no GPU: give the model time for its first words (90 s, not 12)",
    )
    ap.add_argument("--force", action="store_true", help="overwrite an existing server.yaml")
    args = ap.parse_args()

    if TARGET.exists() and not args.force:
        print(f"{TARGET} already exists; left as it is (--force to rewrite)")
        return 0
    text = EXAMPLE.read_text()
    if args.city:
        place = geocode(args.city)
        if not place:
            sys.exit(
                f"setup_config: couldn't find {args.city!r}; try 'City, State' or 'City, Country'"
            )
        lat, lon = f"{place['latitude']:.3f}", f"{place['longitude']:.3f}"
        for key, value in (
            ("nws_lat", lat),
            ("nws_lon", lon),
            ("home_lat", lat),
            ("home_lon", lon),
            ("location", json.dumps(place["name"])),
        ):
            text = set_key(text, "weather", key, value)
        text = set_key(text, "search", "home_city", json.dumps(place["name"]))
        where = ", ".join(str(place.get(k)) for k in ("name", "admin1", "country") if place.get(k))
        print(f"home: {where} ({lat}, {lon})")
    if args.names:
        text = set_household(text, [n.strip() for n in args.names.split(",") if n.strip()])
    if args.model:
        text = set_key(text, "ollama", "model", args.model)
    if args.cpu_llm:
        text = set_key(text, "ollama", "read_timeout_seconds", "90")
        text = set_key(text, "ollama", "deadline_seconds", "180")
    if args.broker:
        text = set_key(text, "mqtt", "broker", args.broker)
    if args.search:
        text = set_key(text, "search", "enabled", "true" if args.search == "on" else "false")
    TARGET.write_text(text)
    TARGET.chmod(0o600)
    print(f"wrote {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
