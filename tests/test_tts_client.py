#!/usr/bin/env python3
"""The TTS client both servers use (antigua_core.tts_client), against two
throwaway TTS servers: cache keys, fallback order, payloads, failures.

Run: python3 tests/test_tts_client.py   (also works under pytest)
"""

import hashlib
import importlib
import json
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")
settings.configure({})
tts_client = importlib.import_module("antigua_core.tts_client")
voices = importlib.import_module("antigua_core.voices")

REQUESTS: list[tuple[int, dict]] = []
DOWN = {"first": False}


class FakeTts(BaseHTTPRequestHandler):
    """A TTS server: records each request and answers with a few bytes."""

    def log_message(self, fmt: str, /, *args: object) -> None:
        """Quiet."""

    def do_POST(self) -> None:
        """POST /tts."""
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        port = self.server.server_address[1]
        REQUESTS.append((port, body))
        if DOWN["first"] and port == FIRST_PORT:
            self.send_response(500)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"RIFF" + body["text"].encode())


def serve() -> ThreadingHTTPServer:
    """A FakeTts on a free port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeTts)
    Thread(target=server.serve_forever, daemon=True).start()
    return server


FIRST, SECOND = serve(), serve()
FIRST_PORT = FIRST.server_address[1]


def old_key(text: str) -> str:
    """The servers' cache key before tts_client: the house voice, English, no tone."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def main() -> None:
    """Run the suite."""
    out = Path(tempfile.mkdtemp())
    urls = tuple(f"http://127.0.0.1:{s.server_address[1]}/tts" for s in (FIRST, SECOND))
    client = tts_client.TtsClient(out_dir=out, urls=urls, timeout=5, speed=0.9)
    house = voices.default().id

    # A new reply: asked of the first server, saved under the same key as before.
    path = client.synthesize("Hello there", voice=house)
    assert Path(path).name == f"cache_{old_key('Hello there')}.wav", path
    assert Path(path).read_bytes() == b"RIFFHello there"
    assert REQUESTS[-1][0] == FIRST_PORT
    sent = REQUESTS[-1][1]
    assert sent["speed"] == 0.9
    assert "lang" not in sent  # English is the TTS servers' default
    assert "say" not in sent
    assert not list(out.glob("*.tmp"))

    # Said again: from the cache, no request.
    before = len(REQUESTS)
    assert client.synthesize("Hello there", voice=house) == path
    assert len(REQUESTS) == before

    # Spanish has its own key and says so.
    es = client.synthesize("Hola", lang="es", voice=house)
    assert es != path
    assert REQUESTS[-1][1]["lang"] == "es"

    # First server failing: the second answers.
    DOWN["first"] = True
    assert client.synthesize("Second try", voice=house)
    assert [port for port, _ in REQUESTS[-2:]] == [FIRST_PORT, SECOND.server_address[1]]

    # Nobody answering: "".
    dead = tts_client.TtsClient(out_dir=out, urls=("http://127.0.0.1:9/tts",), timeout=1)
    assert dead.synthesize("Anyone", voice=house) == ""
    DOWN["first"] = False
    print("PASS — tts_client suite")


def test_tts_client() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
