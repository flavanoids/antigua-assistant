#!/usr/bin/env python3
"""A backup's take-over and hand-back (antigua_core.standby).

Run: python3 tests/test_standby.py   (also works under pytest)
"""

import importlib
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

standby = importlib.import_module("antigua_core.standby")


class FakePrimary(BaseHTTPRequestHandler):
    """/health, /timers and /handoff, as the tests set them."""

    healthy = True
    accept_handoff = True
    handed: ClassVar[list[dict]] = []

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """Health and timers."""
        if self.path == "/health":
            self._send(200 if FakePrimary.healthy else 503, {})
        else:
            self._send(200, {"timers": [{"id": "t1"}]})

    def do_POST(self) -> None:
        """The hand-back."""
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakePrimary.handed.append(body)
        self._send(200 if FakePrimary.accept_handoff else 500, {})

    def log_message(self, fmt: str, /, *args: object) -> None:
        """Quiet."""


class Role:
    """Records what the standby asks of it."""

    def __init__(self) -> None:
        """Nothing yet."""
        self.calls: list = []
        self.changes: dict = {}

    def take_over(self, primary_timers: dict) -> dict:
        """Note the adopted timers."""
        self.calls.append(("take_over", primary_timers["timers"]))
        return {"rev": 1}

    def handback(self, taken: dict) -> dict:
        """What changed (set by the test)."""
        assert taken == {"rev": 1}
        return self.changes

    def stand_down(self, *, handed_timers: bool) -> None:
        """Note it."""
        self.calls.append(("stand_down", handed_timers))


def main() -> None:
    """Run the suite."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakePrimary)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with tempfile.TemporaryDirectory() as tmp:
        link = standby.PrimaryLink(
            health_url=f"{base}/health",
            timers_url=f"{base}/timers",
            handoff_url=f"{base}/handoff",
            timers_path=Path(tmp) / "primary_timers.json",
        )
        role = Role()
        box = standby.Standby(link, role)

        # Up: its timers are copied; no copy yet means none.
        assert box.load_primary_timers() == {"timers": [], "alive_until": 0}
        assert box.primary_up()
        box.mirror_primary_timers()
        assert box.load_primary_timers()["timers"] == [{"id": "t1"}]

        # Taking over adopts that copy, once.
        FakePrimary.healthy = False
        assert not box.primary_up()
        box.activate("test")
        box.activate("again")
        assert box.active
        assert role.calls == [("take_over", [{"id": "t1"}])]

        # Nothing changed: stand down without a hand-back.
        box.deactivate("test")
        assert not box.active
        assert role.calls[-1] == ("stand_down", False)
        assert FakePrimary.handed == []

        # Timers changed but the primary refuses them: stay active.
        box.activate("test")
        role.changes = {"timers": []}
        FakePrimary.accept_handoff = False
        box.deactivate("test")
        assert box.active
        assert role.calls[-1][0] == "take_over"

        # It takes them: hand back, then stand down with them handed.
        FakePrimary.accept_handoff = True
        box.deactivate("test")
        assert not box.active
        assert role.calls[-1] == ("stand_down", True)
        assert FakePrimary.handed[-1] == {"timers": []}
    server.shutdown()
    print("PASS — standby suite")


def test_standby() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
