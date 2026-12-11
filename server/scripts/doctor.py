#!/usr/bin/env python3
"""Check an Antigua install and say what to fix, in plain words.

    server/scripts/doctor.py              # this box, as a server
    server/scripts/doctor.py --satellite  # this box, as a speaker (Pi)

Every line is a check; anything not OK comes with the next step to take.
Exit status is the number of failed checks (warnings don't count).
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

import requests
import yaml

REPO = Path(__file__).resolve().parents[2]
EXAMPLE_NAMES = {"Alex", "Katherine", "Sean", "Jordan", "Riley"}
EXAMPLE_POINT = (40.713, -74.006)
OK, WARN, FAIL = "ok", "warn", "FAIL"
MARK = {OK: "\033[32m✓\033[0m", WARN: "\033[33m!\033[0m", FAIL: "\033[31m✗\033[0m"}


class Report:
    """Collects check results and prints them as they come."""

    def __init__(self) -> None:
        """Start with nothing failed."""
        self.failed = 0
        self.plain = not sys.stdout.isatty()

    def line(self, state: str, what: str, fix: str = "") -> None:
        """Print one result; a fix is printed under anything not OK."""
        mark = state if self.plain else MARK[state]
        print(f"  {mark} {what}")
        if fix and state != OK:
            print(f"      → {fix}")
        self.failed += state == FAIL

    def section(self, title: str) -> None:
        """A heading for the next few checks."""
        print(f"\n{title}")


def tcp(url_or_host: str, port: int | None = None, timeout: float = 2) -> bool:
    """True if something accepts a TCP connection there."""
    if "://" in url_or_host:
        u = urlsplit(url_or_host)
        host, port = u.hostname or "", u.port or (443 if u.scheme == "https" else 80)
    else:
        host = url_or_host
    try:
        socket.create_connection((host, port or 0), timeout=timeout).close()
    except OSError:
        return False
    return True


def get(url: str, timeout: float = 4) -> requests.Response | None:
    """GET, or None when it can't be reached at all."""
    try:
        return requests.get(url, timeout=timeout)
    except requests.RequestException:
        return None


def load_config(rep: Report) -> dict:
    """server.yaml, or the example with a failed check when it's missing."""
    rep.section("Config")
    path = REPO / "server/config/server.yaml"
    if not path.exists():
        rep.line(
            FAIL,
            "server/config/server.yaml is missing (running on the example's placeholders)",
            "./install.sh server, or server/scripts/setup_config.py --city ... --names ...",
        )
        path = REPO / "server/config/server.example.yaml"
    else:
        rep.line(OK, "server/config/server.yaml")
        if path.stat().st_mode & 0o077:
            rep.line(
                WARN,
                "server.yaml is readable by other users",
                "chmod 600 server/config/server.yaml",
            )
    cfg = yaml.safe_load(path.read_text()) or {}
    names = {str(p.get("name")) for p in cfg.get("household") or []}
    if names and names <= EXAMPLE_NAMES:
        rep.line(
            WARN,
            "household still lists the example names",
            "set household: in server.yaml to the people who live there",
        )
    w = cfg.get("weather") or {}
    if (w.get("home_lat"), w.get("home_lon")) == EXAMPLE_POINT:
        rep.line(
            WARN,
            "the weather point is still the example's (New York)",
            'server/scripts/setup_config.py --city "Your Town, State" --force',
        )
    return cfg


def check_ollama(rep: Report, cfg: dict) -> None:
    """Language model (Ollama)."""
    rep.section("Language model (Ollama)")
    o = cfg.get("ollama") or {}
    host, model = o.get("host", "http://localhost:11434"), o.get("model", "")
    r = get(f"{host}/api/tags")
    if r is None or not r.ok:
        rep.line(
            FAIL,
            f"Ollama isn't answering at {host}",
            "install it from https://ollama.com, then: systemctl status ollama",
        )
    else:
        have = {m.get("name") for m in r.json().get("models", [])}
        if model in have or f"{model}:latest" in have:
            rep.line(OK, f"Ollama has {model}")
        else:
            rep.line(FAIL, f"Ollama doesn't have {model}", f"ollama pull {model}")


def check_stt(rep: Report, cfg: dict) -> None:
    """Speech to text."""
    rep.section("Speech to text")
    gpu_url = (cfg.get("whisper") or {}).get("gpu_url", "")
    if gpu_url and tcp(gpu_url):
        rep.line(OK, f"whisper.cpp at {gpu_url}")
    elif importlib.util.find_spec("faster_whisper") is None:
        rep.line(
            FAIL,
            "no whisper.cpp server and no faster-whisper",
            "venv/bin/pip install -r server/requirements.txt",
        )
    else:
        rep.line(
            WARN,
            "whisper.cpp isn't running; using faster-whisper on the CPU (slower)",
            "./install.sh server --stt gpu builds whisper.cpp",
        )


def check_voice(rep: Report, cfg: dict) -> None:
    """Voice."""
    rep.section("Voice")
    tts = (cfg.get("tts") or {}).get("remote_url", "http://127.0.0.1:5500/tts")
    base = tts.rsplit("/", 1)[0]
    r = get(f"{base}/health")
    if r is None or not r.ok:
        rep.line(
            FAIL, f"the voice server isn't answering at {base}", "systemctl status antigua-tts"
        )
    else:
        front_info = (r.json() or {}).get("front")
        front = "zonos3" if front_info else f"kokoro ({(r.json() or {}).get('g2p', 'espeak')})"
        rep.line(OK, f"voice server up, speaking with {front}")
        zonos_dropin = Path("/etc/systemd/system/antigua-tts.service.d/50-zonos.conf")
        if front.startswith("kokoro") and zonos_dropin.exists():
            rep.line(
                WARN, "ZONOS is set up but Kokoro is answering", "systemctl status antigua-zonos"
            )
    if not (REPO / "models/kokoro-v1.0.onnx").exists():
        rep.line(
            WARN,
            "Kokoro's model isn't in models/ (it's the backup voice)",
            "./install.sh server downloads it",
        )


def check_search(rep: Report, cfg: dict) -> None:
    """Web search."""
    rep.section("Web search")
    s = cfg.get("search") or {}
    if not s.get("enabled"):
        rep.line(
            WARN,
            "search is off; questions about news, scores and facts will be thinner",
            "./install.sh server --search on (needs Docker)",
        )
    else:
        r = get(f"{s.get('url', 'http://localhost:8080')}/search?q=test&format=json", timeout=8)
        if r is None:
            rep.line(
                FAIL,
                f"SearXNG isn't answering at {s.get('url')}",
                "cd searxng && docker compose up -d",
            )
        elif not r.ok:
            rep.line(
                FAIL,
                f"SearXNG answered {r.status_code}",
                "check searxng/searxng/settings.yml: json must be in search.formats",
            )
        else:
            rep.line(OK, "SearXNG answers")


def check_mqtt(rep: Report, cfg: dict) -> None:
    """Speaker link (MQTT)."""
    rep.section("Speaker link (MQTT)")
    m = cfg.get("mqtt") or {}
    broker = str(m.get("broker", "localhost"))
    if tcp(broker, int(m.get("port", 1883))):
        rep.line(OK, f"MQTT broker at {broker}")
    else:
        rep.line(
            FAIL,
            f"no MQTT broker at {broker}:{m.get('port', 1883)}",
            "single room: sudo apt install mosquitto; whole house: is the Pi up?",
        )


def check_mic(rep: Report, _cfg: dict) -> None:
    """Microphone."""
    rep.section("Microphone")
    bridge = REPO / "kitchen-mic/bridge/config.yaml"
    if not bridge.exists():
        rep.line(
            WARN,
            "no microphone set up; you can still type (server/scripts/ask.py)",
            "flash an ESPHome voice device: kitchen-mic/README.md",
        )
    else:
        dev = (yaml.safe_load(bridge.read_text()) or {}).get("device") or {}
        if tcp(str(dev.get("host")), int(dev.get("port", 6053))):
            rep.line(OK, f"microphone at {dev.get('host')}")
        else:
            rep.line(
                FAIL,
                f"the microphone at {dev.get('host')} isn't answering",
                "is it powered and on Wi-Fi? Check the address in kitchen-mic/bridge/config.yaml",
            )


def check_antigua(rep: Report, cfg: dict) -> None:
    """Antigua."""
    rep.section("Antigua")
    port = int((cfg.get("server") or {}).get("port", 9393))
    r = get(f"http://127.0.0.1:{port}/health")
    if r is None:
        rep.line(
            FAIL,
            f"the server isn't answering on :{port}",
            "systemctl status antigua-server; tail logs/server.log",
        )
    else:
        rep.line(OK, f"the server answers on :{port}")


def check_server(rep: Report, cfg: dict) -> None:
    """The model, speech in and out, search, MQTT, the mic and the server itself."""
    for check in (
        check_ollama,
        check_stt,
        check_voice,
        check_search,
        check_mqtt,
        check_mic,
        check_antigua,
    ):
        check(rep, cfg)


def check_satellite(rep: Report) -> None:
    """The speaker side: config, audio player, broker and the server it plays from."""
    rep.section("Speaker (satellite)")
    path = REPO / "config/satellite.yaml"
    if not path.exists():
        rep.line(
            FAIL, "config/satellite.yaml is missing", "./install.sh satellite --server <address>"
        )
        return
    cfg = yaml.safe_load(path.read_text()) or {}
    rep.line(OK, "config/satellite.yaml")
    if shutil.which("paplay"):
        rep.line(OK, "paplay (audio out)")
    else:
        rep.line(FAIL, "paplay isn't installed", "sudo apt install pulseaudio-utils")
    m = cfg.get("mqtt") or {}
    if tcp(str(m.get("broker", "localhost")), int(m.get("port", 1883))):
        rep.line(OK, "MQTT broker")
    else:
        rep.line(
            FAIL,
            "no MQTT broker here",
            "systemctl status mosquitto"
            if shutil.which("mosquitto")
            else "sudo apt install mosquitto",
        )
    srv = cfg.get("server") or {}
    host, port = str(srv.get("host")), int(srv.get("port", 9393))
    if tcp(host, port):
        rep.line(OK, f"Antigua server at {host}:{port}")
    else:
        rep.line(
            FAIL,
            f"can't reach the Antigua server at {host}:{port}",
            "is it running, and is server.host in config/satellite.yaml right?",
        )


def main() -> int:
    """Run the checks for this box's role."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--satellite", action="store_true", help="check this box as a speaker")
    ap.add_argument("--server", action="store_true", help="check this box as the server (default)")
    args = ap.parse_args()
    rep = Report()
    if args.satellite:
        check_satellite(rep)
    if args.server or not args.satellite:
        check_server(rep, load_config(rep))
    print("\nAll good." if not rep.failed else f"\n{rep.failed} to fix.")
    return min(rep.failed, 100)


if __name__ == "__main__":
    sys.exit(main())
