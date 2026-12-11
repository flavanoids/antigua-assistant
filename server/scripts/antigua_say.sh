#!/usr/bin/env bash
# Ask Antigua something on a schedule, as if it were said to her, without her
# answering out loud (quiet: the skill still runs, e.g. music still plays).
# Used by systemd timers; see docs/scheduled_requests.md.
#   antigua_say.sh "play classical for the dogs"
set -euo pipefail
text="${1:?usage: antigua_say.sh \"<request>\"}"
url="${ANTIGUA_URL:-http://localhost:9393}"
body=$(python3 -c 'import json,sys; print(json.dumps({"text": sys.argv[1], "quiet": True, "conversation_id": "scheduled"}))' "$text")
reply=$(curl -sS --fail -m 60 "$url/pipeline_text" -H 'Content-Type: application/json' -d "$body")
echo "asked: $text -> $(python3 -c 'import json,sys; print(json.load(sys.stdin).get("response",""))' <<<"$reply")"
