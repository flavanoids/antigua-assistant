#!/bin/sh
# Try-out config (docker/compose.try.yaml). First start: server.yaml from the
# example, for ANTIGUA_CITY if set. Every start: point it at the compose
# services and turn off what needs hardware or accounts. To change the town
# later: exec setup_config.py --city ... --force, then restart.
set -e
if [ ! -f "$ANTIGUA_CONFIG" ]; then
  python server/scripts/setup_config.py --model "${ANTIGUA_MODEL:-qwen3.5:4b}" \
    --search on ${ANTIGUA_CITY:+--city "$ANTIGUA_CITY"}
fi
python - <<'PY'
import os, yaml
path = os.environ["ANTIGUA_CONFIG"]
cfg = yaml.safe_load(open(path))
cfg["ollama"].update(host=os.environ.get("OLLAMA_HOST", "http://ollama:11434"),
                     model=os.environ.get("ANTIGUA_MODEL", cfg["ollama"]["model"]),
                     read_timeout_seconds=90, deadline_seconds=180)  # CPU: first words take a while
cfg["search"].update(enabled=True, url=os.environ.get("SEARXNG_URL", "http://searxng:8080"))
cfg["mqtt"]["broker"] = "localhost"              # no speaker in the try-out
cfg["tts"].update(remote_url="", fallback_url="")
cfg.setdefault("music", {})["enabled"] = False   # needs Music Assistant
cfg["mcp"]["servers"] = {}                       # TV, lights: install those MCP servers first
yaml.safe_dump(cfg, open(path, "w"), sort_keys=False)
PY
exec "$@"
