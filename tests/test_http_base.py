#!/usr/bin/env python3
"""The request plumbing both servers share (antigua_core.http_base), over
real HTTP on a throwaway port: JSON bodies, turn replies, uploads, HEAD.

Run: python3 tests/test_http_base.py   (also works under pytest)
"""

import http.client
import importlib
import sys
import tempfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import requests

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")

settings.configure({})

http_base = importlib.import_module("antigua_core.http_base")
pipeline = importlib.import_module("antigua_core.pipeline")

AUDIO_DIR = Path(tempfile.mkdtemp())
(AUDIO_DIR / "reply.wav").write_bytes(b"RIFF0000WAVE")
PUBLISHED: list[tuple[str, object]] = []
TURNS: list[dict] = []
HEALTH = {"ok": True}
SAVED: list[Path] = []


def fake_dispatch(text, conversation_id="", **kw):
    """Stands in for pipeline.dispatch_text: records the turn, answers with a file."""
    TURNS.append({"text": text, "conversation_id": conversation_id, **kw})
    return {
        "response": f"you said {text}",
        "audio_file": str(AUDIO_DIR / "reply.wav"),
        "expects_reply": True,
    }


class Handler(http_base.AntiguaRequestHandler):
    """A server's handler, minus the server: the base plus a few test routes."""

    audio_dirs = (AUDIO_DIR,)
    upload_dir = AUDIO_DIR
    publish = staticmethod(lambda topic, payload: PUBLISHED.append((topic, payload)))
    audio_url_for = staticmethod(lambda wav: f"http://test/audio/{Path(wav).name}")

    def healthy(self):
        """Whatever the test says."""
        return HEALTH["ok"]

    def do_POST(self):
        """/pipeline_text from the base; /upload and /json exercise its helpers."""
        if self.path == "/pipeline_text":
            self.handle_pipeline_text()
        elif self.path == "/upload":
            path = self.save_upload()
            if path is not None:
                SAVED.append(path)
                self.respond_turn({"response": "ok", "transcript": path.read_text()})
        elif self.path == "/json":
            data = self.read_json(empty_ok=True)
            if data is not None:
                self.send_json(200, data)


def oversized_status(port: int) -> int:
    """POST a body whose Content-Length claims a gigabyte; the status it gets."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", "/json")
    conn.putheader("Content-Length", str(10**9))
    conn.endheaders(b"{}")
    status = conn.getresponse().status
    conn.close()
    return status


def main():
    """Run the suite."""
    real_dispatch = pipeline.dispatch_text
    pipeline.dispatch_text = fake_dispatch
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    timeout = 10

    def post(path: str, **kw: object) -> requests.Response:
        return requests.post(base + path, timeout=timeout, **kw)

    def head(path: str) -> int:
        return requests.head(base + path, timeout=timeout).status_code

    try:
        # A typed turn: silent by default, every reply field present, timed.
        r = post(
            "/pipeline_text",
            json={"text": " hi ", "language": "es"},
            headers={"X-Conversation-ID": "c1"},
        )
        body = r.json()
        assert r.status_code == 200, r.text
        assert body["response"] == "you said hi"
        assert body["expects_reply"] is True
        assert body["audio_url"] == "http://test/audio/reply.wav"
        assert body["chat_mode"] is False
        assert body["voice_capture"] is None
        assert "total_s" in body
        assert TURNS[-1] == {
            "text": "hi",
            "conversation_id": "c1",
            "follow_up": False,
            "quiet": True,
            "language": "es",
        }
        assert PUBLISHED == []
        # quiet false publishes the reply and "ready"; unknown languages aren't passed on.
        post("/pipeline_text", json={"text": "yo", "quiet": False, "language": "fr"})
        assert [topic for topic, _ in PUBLISHED] == ["antigua/response", "antigua/status"]
        assert "language" not in TURNS[-1]

        # Bad bodies: 400s with a reason, never a traceback.
        assert post("/pipeline_text", data="nope").json() == {"error": "invalid JSON"}
        assert post("/pipeline_text", json=[1]).json() == {"error": "expected a JSON object"}
        assert post("/pipeline_text", json={"text": "  "}).status_code == 400
        assert post("/json").json() == {}  # empty_ok
        assert oversized_status(server.server_address[1]) == 413

        # An upload lands in upload_dir under a fresh name.
        assert post("/upload", data=b"pcm").json()["transcript"] == "pcm"
        assert SAVED[-1].parent == AUDIO_DIR

        # HEAD: audio by name only (no paths), and /health follows healthy().
        assert head("/audio/reply.wav") == 200
        assert head("/audio/missing.wav") == 404
        assert head("/audio/..%2Freply.wav") == 404
        assert head("/health") == 200
        HEALTH["ok"] = False
        assert head("/health") == 503
    finally:
        pipeline.dispatch_text = real_dispatch
        server.shutdown()
        server.server_close()
    print("PASS — http_base suite")


def test_http_base():
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
