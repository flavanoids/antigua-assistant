#!/usr/bin/env python3
"""Type to Antigua: the same pipeline a spoken request takes, after speech-to-text.

    server/scripts/ask.py "what's the weather tomorrow"
    server/scripts/ask.py                 # a prompt; follow-ups keep the context
    server/scripts/ask.py --server http://10.77.0.1:9393

Standard library only, so it runs anywhere with Python 3.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import urllib.parse
import uuid


def ask(server: str, text: str, conversation: str, *, follow_up: bool) -> str:
    """One turn: POST /pipeline_text and return what Antigua would say."""
    url = urllib.parse.urlsplit(server)
    conn_type = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = conn_type(url.netloc, timeout=120)
    body = json.dumps({"text": text, "conversation_id": conversation, "follow_up": follow_up})
    try:
        conn.request(
            "POST",
            f"{url.path.rstrip('/')}/pipeline_text",
            body,
            {"Content-Type": "application/json"},
        )
        data = json.load(conn.getresponse())
    finally:
        conn.close()
    return str(data.get("response") or data.get("error") or "(no reply)")


def main() -> int:
    """Ask once from the command line, or keep a prompt open."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("text", nargs="*", help="what to ask; leave out for a prompt")
    ap.add_argument("--server", default="http://127.0.0.1:9393", help="Antigua server URL")
    args = ap.parse_args()
    conversation = uuid.uuid4().hex
    try:
        if args.text:
            print(ask(args.server, " ".join(args.text), conversation, follow_up=False))
            return 0
        print("Ask Antigua anything. Ctrl-D to quit.")
        first = True
        while True:
            try:
                line = input("> ").strip()
            except EOFError:
                print()
                return 0
            if line:
                print(ask(args.server, line, conversation, follow_up=not first))
                first = False
    except OSError as e:
        print(f"Can't reach Antigua at {args.server}: {e}", file=sys.stderr)
        print("Is it running? docker compose -f docker/compose.try.yaml ps", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
