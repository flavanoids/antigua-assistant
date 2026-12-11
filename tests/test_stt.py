#!/usr/bin/env python3
"""Speech to text (antigua_core.stt) without loading a model: a fake
whisper-server for the GPU path, a fake faster-whisper for the CPU path.

Run: python3 tests/test_stt.py   (also works under pytest)
"""

import importlib
import json
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

importlib.import_module("_isolated")  # a temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

settings = importlib.import_module("antigua_core.settings")
settings.configure({})
stt = importlib.import_module("antigua_core.stt")

GPU_SAYS = {"text": " - Pause. *whistling* [music] the music "}


class FakeWhisperServer(BaseHTTPRequestHandler):
    """whisper-server's /inference: answers GPU_SAYS."""

    def log_message(self, fmt: str, /, *args: object) -> None:
        """Quiet."""

    def do_POST(self) -> None:
        """POST /inference."""
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps(GPU_SAYS).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeModel:
    """faster-whisper's WhisperModel, saying fixed segments."""

    def __init__(self, *segments: tuple[str, float, float]) -> None:
        """Segments as (text, no_speech_prob, avg_logprob)."""
        self.segments = [
            SimpleNamespace(text=t, no_speech_prob=n, avg_logprob=lp) for t, n, lp in segments
        ]
        self.options: dict[str, object] = {}

    def transcribe(self, audio: str, **options: object) -> tuple[list[SimpleNamespace], None]:
        """The fixed segments."""
        self.options = {"audio": audio, **options}
        return self.segments, None

    def get(self) -> "FakeModel":
        """LazyModel.get."""
        return self


def main() -> None:
    """Run the suite."""
    clip = Path(tempfile.mkdtemp()) / "clip.wav"
    clip.write_bytes(b"RIFF")

    # The backup: CPU only, noise dropped, beam 5.
    backup = stt.Transcriber(
        stt.SttSettings(model="small.en", beam=5, drop_noise=True, prompt="Antigua")
    )
    backup._cpu = FakeModel(
        (" Turn on", 0.1, -0.2), (" mmm", 0.6, -1.4), (" the lights", 0.2, -0.5)
    )
    heard = backup.transcribe(str(clip))
    # Joined as before: " ".join of segments that start with a space.
    assert heard["text"] == "Turn on  the lights", heard
    assert heard["confidence"] == 0.9
    assert backup._cpu.options["beam_size"] == 5
    assert backup._cpu.options["initial_prompt"] == "Antigua"
    assert not backup.can_be_careful
    backup._cpu = FakeModel((" Thanks for watching!", 0.1, -0.2))
    phantom = backup.transcribe(str(clip))
    assert phantom["text"] == ""
    assert phantom["confidence"] == 0.0

    # The primary without noise dropping keeps every segment.
    plain = stt.Transcriber(stt.SttSettings())
    plain._cpu = FakeModel((" mmm", 0.6, -1.4))
    assert plain.transcribe(str(clip))["text"] == "mmm"

    # The GPU path: sound tags and dialogue dashes stripped, the language given.
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeWhisperServer)
    Thread(target=server.serve_forever, daemon=True).start()
    gpu = stt.Transcriber(
        stt.SttSettings(gpu_url=f"http://127.0.0.1:{server.server_address[1]}/inference")
    )
    out = gpu.transcribe(str(clip))
    assert out["text"] == "Pause. the music", out
    assert out["language"] == "en"
    # Hotwords go to the CPU (the GPU server has none); a dead GPU server does too.
    gpu._cpu = FakeModel((" re-heard", 0.1, -0.2))
    assert gpu.transcribe(str(clip), hotwords="Ne-Yo")["text"] == "re-heard"
    server.shutdown()
    server.server_close()
    assert gpu.transcribe(str(clip))["text"] == "re-heard"
    print("PASS — stt suite")


def test_stt() -> None:
    """Pytest entry."""
    main()


if __name__ == "__main__":
    main()
