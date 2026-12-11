#!/usr/bin/env python3
"""Streaming replies a sentence at a time (antigua_core.chat_stream), from a
fake Ollama that streams chosen chunks.

Run: python3 tests/test_chat_stream.py   (also works under pytest)
"""

import importlib
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")
settings.configure({})
chat_stream = importlib.import_module("antigua_core.chat_stream")

SCRIPT: dict[str, object] = {"chunks": [], "reason": "stop", "break": False}
SENT: list[dict] = []


class FakeOllama(BaseHTTPRequestHandler):
    """POST /api/chat: streams SCRIPT's chunks, then done (or breaks off)."""

    def log_message(self, fmt: str, /, *args: object) -> None:
        """Quiet."""

    def do_POST(self) -> None:
        """Stream the script."""
        SENT.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()
        for chunk in SCRIPT["chunks"]:
            self.wfile.write(json.dumps({"message": {"content": chunk}}).encode() + b"\n")
            self.wfile.flush()
        if SCRIPT["break"]:
            self.wfile.write(b'{"message": {"content": "half')  # a broken line, then nothing
            return
        done = {
            "done": True,
            "done_reason": SCRIPT["reason"],
            "eval_count": 10,
            "eval_duration": 10**9,
        }
        self.wfile.write(json.dumps(done).encode() + b"\n")


def run(
    chunks: list[str], *, reason: str = "stop", broken: bool = False, check=None
) -> tuple[list[str], object]:
    """Stream chunks through a ChatStream; (what it yielded, the stream)."""
    SCRIPT.update(chunks=chunks, reason=reason, **{"break": broken})
    stream = chat_stream.ChatStream(MODEL, [{"role": "user", "content": "hi"}], check=check)
    return list(stream), stream


SERVER = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
Thread(target=SERVER.serve_forever, daemon=True).start()
MODEL = chat_stream.ChatModel(
    host=f"http://127.0.0.1:{SERVER.server_address[1]}",
    model="m",
    num_ctx=8192,
    keep_alive="15m",
    max_tokens=65,
    temperature=0.4,
    timeout=(2, 5),
)


def main() -> None:
    """Run the suite."""
    # Sentences as they complete; "3." then "5" is a decimal, not an end.
    said, s = run(["It's Qwen 3.", "5. It runs ", "here! Ask me at 7 p.m. tonight", " or later."])
    assert said == ["It's Qwen 3.5.", "It runs here!", "Ask me at 7 p.m. tonight or later."], said
    assert s.text == "It's Qwen 3.5. It runs here! Ask me at 7 p.m. tonight or later."
    assert SENT[-1]["options"] == {"num_predict": 65, "temperature": 0.4, "num_ctx": 8192}
    assert SENT[-1]["stream"] is True
    assert SENT[-1]["keep_alive"] == "15m"

    # Cut off by num_predict mid-sentence: the fragment is neither said nor kept.
    said, s = run(["One whole sentence. And then the", " model ran out"], reason="length")
    assert said == ["One whole sentence."]
    assert s.text == "One whole sentence."

    # ...unless it's all there is: a clipped answer beats silence.
    said, _ = run(["Only a fragment"], reason="length")
    assert said == ["Only a fragment"]

    # A check drops sentences and says why.
    said, s = run(["It's 99 degrees. Have fun."], check=lambda x: "weather" if "99" in x else None)
    assert said == ["Have fun."]
    assert s.dropped == {"weather"}

    # The connection closing mid-reply (a half line, no "done"): what was said stands.
    said, s = run(["Said this. "], broken=True)
    assert said == ["Said this."]
    assert not s.failed
    said, s = run([], broken=True)
    assert said == []
    assert s.text == ""

    # Ollama not there at all.
    dead = chat_stream.ChatModel(
        host="http://127.0.0.1:9",
        model="m",
        num_ctx=1,
        keep_alive=-1,
        max_tokens=1,
        temperature=0,
        timeout=(1, 1),
    )
    stream = chat_stream.ChatStream(dead, [])
    assert list(stream) == [chat_stream.TROUBLE]
    assert stream.failed
    print("PASS — chat_stream suite")


def test_chat_stream() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
