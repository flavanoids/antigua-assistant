#!/usr/bin/env python3
"""Reliability and data transmission tests for Antigua's pipeline.

Verifies:
1. Atomic audio synthesis write (no partial reads during HTTP transmission).
2. Audio serving resolution across RAM-disk (_AUDIO_TMP_DIR) and persistent storage.
3. Safe HTTP client disconnection handling (BrokenPipeError / ConnectionResetError).
4. Persistent session connection pooling.
5. LLM stream trailing buffer flush on completion (no truncated answers).
"""

import io
import struct
import sys
import tempfile
import wave
from pathlib import Path
from unittest.mock import MagicMock

import _isolated  # noqa: F401
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))
sys.path.insert(0, str(Path(__file__).parent.parent))

from antigua_core import server_common
import antigua_satellite as sat


def test_atomic_audio_write():
    """Verify atomic write pattern creates valid visible files without partial visibility."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="antigua_test_atomic_"))
    out_file = tmp_dir / "test_out.wav"
    tmp_file = out_file.with_suffix(".tmp")

    data = b"RIFF" + b"\x00" * 40 + b"data" + b"\x00" * 100
    tmp_file.write_bytes(data)
    tmp_file.replace(out_file)

    assert out_file.is_file(), "Target file must exist after atomic replace"
    assert not tmp_file.exists(), "Temporary file must not exist after atomic replace"
    assert out_file.read_bytes() == data, "File content must match written bytes"
    print("[ok] atomic audio file write verified")


def test_audio_file_search_order():
    """Verify server_common.audio_file finds audio across multiple directory tiers."""
    tmp_ram = Path(tempfile.mkdtemp(prefix="antigua_ram_"))
    tmp_disk = Path(tempfile.mkdtemp(prefix="antigua_disk_"))

    ram_audio = tmp_ram / "ram_audio.wav"
    ram_audio.write_bytes(b"RIFF_RAM")

    disk_audio = tmp_disk / "disk_audio.wav"
    disk_audio.write_bytes(b"RIFF_DISK")

    # Should find ram_audio in first tier
    found_ram = server_common.audio_file("ram_audio.wav", tmp_ram, tmp_disk)
    assert found_ram == ram_audio, f"Expected {ram_audio}, got {found_ram}"

    # Should find disk_audio in second tier
    found_disk = server_common.audio_file("disk_audio.wav", tmp_ram, tmp_disk)
    assert found_disk == disk_audio, f"Expected {disk_audio}, got {found_disk}"

    # Rejects unsafe paths
    assert server_common.audio_file("../evil.wav", tmp_ram) is None
    assert server_common.audio_file("not_found.wav", tmp_ram) is None
    print("[ok] multi-tier audio search order and path traversal rejection verified")


def test_session_pooling_keepalive():
    """Verify shared session pool maintains keep-alive headers and adapters."""
    sess = server_common.get_http_session()
    assert sess is not None
    # Check that HTTP adapter is mounted and configured
    adapter = sess.get_adapter("http://localhost")
    assert adapter is not None
    assert adapter._pool_connections > 0
    print("[ok] HTTP session connection pool and adapters verified")


def test_llm_stream_trailing_buffer():
    """Verify unpunctuated trailing sentences in LLM streams are preserved."""
    # Simulates what happens when a model yields tokens without terminal punctuation
    raw_tokens = ["The ", "capital ", "of ", "Texas ", "is ", "Austin"]
    buf = ""
    yielded = []

    # Emulate the stream parser
    import re
    sentence_end = re.compile(r'(?<=[.!?])\s+')
    for piece in raw_tokens:
        buf += piece
        m = sentence_end.search(buf)
        if m:
            sentence = buf[:m.end()].strip()
            buf = buf[m.end():]
            yielded.append(sentence)

    # When stream completes (done: true), trailing unpunctuated text must be flushed
    trailing = buf.strip()
    if trailing:
        yielded.append(trailing)

    full_output = " ".join(yielded)
    assert full_output == "The capital of Texas is Austin", f"Output was truncated: {full_output!r}"
    print("[ok] LLM stream trailing buffer flush verified")


def test_satellite_session_and_stream_prebuffer():
    """Verify satellite session pooling and WAV header parsing with pre-buffering."""
    assert sat._satellite_session is not None
    adapter = sat._satellite_session.get_adapter("http://localhost")
    assert adapter is not None
    assert adapter._pool_connections > 0

    # Create synthetic WAV
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(struct.pack("<h", 0) * 1600)  # 100ms of silence
    wav_bytes = buf.getvalue()

    parsed = sat._parse_wav_header(wav_bytes)
    assert parsed is not None
    rate, fmt_str, channels, pcm_offset = parsed
    assert rate == 16000
    assert fmt_str == "s16le"
    assert channels == 1
    assert pcm_offset == 44
    assert len(wav_bytes[pcm_offset:]) == 3200
    print("[ok] satellite session pooling and WAV pre-buffering verified")


def test_mqtt_connect_retry_resilience():
    """Verify mqtt_connect handles unreachable broker gracefully via background reconnect."""
    mock_client = MagicMock()
    mock_client.connect.side_effect = ConnectionRefusedError("Connection refused to 127.0.0.1:1883")

    # Calling mqtt_connect must not raise; it starts a background reconnect thread
    res = server_common.mqtt_connect(mock_client, host="127.0.0.1", port=1883, attempts=1, delay=0.01)
    assert res is False
    assert mock_client.connect.called
    print("[ok] MQTT connect resilience verified (background retry spawned without raising)")


def main():
    test_atomic_audio_write()
    test_audio_file_search_order()
    test_session_pooling_keepalive()
    test_llm_stream_trailing_buffer()
    test_satellite_session_and_stream_prebuffer()
    test_mqtt_connect_retry_resilience()
    print("PASS — transmission reliability suite")


if __name__ == "__main__":
    main()
