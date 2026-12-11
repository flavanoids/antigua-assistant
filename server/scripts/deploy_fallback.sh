#!/usr/bin/env bash
# Deploy the failover stack to the backup box (run from the primary; safe to re-run).
#
#   antigua-fallback.service       server/antigua.py --role backup on :9394 —
#                                  idle (TTS-only box) until the primary is down
#   antigua-tts.service            kokoro_tts_server_flask.py on :5500 — backup TTS
#   kitchen-bridge-standby.service kitchen_bridge.py with standby_for_host —
#                                  takes the reSpeaker only while the primary is gone
#   server/mcp/venv, venv-atv      the Roku/Govee/Apple TV MCP servers the
#                                  fallback spawns on takeover (same pins)
#
# Mirrors the repo layout under $DEST so antigua_core's BASE_DIR resolves to
# $DEST and data/ lands in $DEST/data (memories/lists are kept in sync by
# root's crontab on the primary). Timers are deliberately not synced: both
# servers would fire them.
#
#   deploy_fallback.sh [--ref <git rev>] [--core-only | --voices-only]
#
# Code ships from a git commit (default HEAD), never the working tree: an
# uncommitted edit on the primary doesn't reach the backup by accident. Config,
# secrets and data (git-ignored) still come from this checkout. --core-only
# syncs antigua_core, static audio and the fallback server, restarts
# antigua-fallback and smoke-tests it: the quick path after a code change
# (health_alerts.py's "drift" alert asks for it). --voices-only syncs only the
# voice packs and restarts the backup's TTS, which reads them at start: what
# voice_offer.py runs after a new voice is built or made the house voice.
set -euo pipefail

REF=HEAD
CORE_ONLY=0
VOICES_ONLY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --ref) REF=${2:?--ref needs a git rev}; shift 2 ;;
        --core-only) CORE_ONLY=1; shift ;;
        --voices-only) VOICES_ONLY=1; shift ;;
        *) echo "usage: $0 [--ref <git rev>] [--core-only | --voices-only]" >&2; exit 2 ;;
    esac
done

REPO=$(cd "$(dirname "$0")/../.." && pwd)
# Hosts and paths live in the git-ignored deploy.env (template: deploy.env.example).
ENV_FILE="$REPO/server/scripts/deploy.env"
[ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE — copy deploy.env.example and fill it in" >&2; exit 1; }
# shellcheck source=deploy.env.example
. "$ENV_FILE"
HOST=${FALLBACK_SSH:?set FALLBACK_SSH in deploy.env}
DEST=${FALLBACK_DIR:?set FALLBACK_DIR in deploy.env}
TTS_DIR=${FALLBACK_TTS_DIR:?set FALLBACK_TTS_DIR in deploy.env}
PRIMARY_IP=${PRIMARY_IP:?set PRIMARY_IP in deploy.env}
FALLBACK_WG_IP=${FALLBACK_WG_IP:?set FALLBACK_WG_IP in deploy.env}
RENDER="$REPO/venv/bin/python3 $REPO/server/scripts/render_unit.py --dir $DEST"

# The tracked code, exported from $REF. No group/other write anywhere: these
# run as root on the backup (they were 666 until 2026-11-19).
SRC=$(mktemp -d)
trap 'rm -rf "$SRC"' EXIT
git -C "$REPO" archive "$REF" | tar -x -C "$SRC"
REV=$(git -C "$REPO" rev-parse --short "$REF")
if ! git -C "$REPO" diff --quiet "$REF" -- server/antigua_core server/antigua.py server/antigua_fallback_server.py \
        server/static_audio kitchen-mic/bridge/kitchen_bridge.py; then
    echo "note: the working tree differs from $REV in deployed code — deploying $REV, not your edits" >&2
fi
RSYNC="rsync -az --chmod=go-w"

ZONOS_DIR=${FALLBACK_ZONOS_DIR:-}           # set: the backup speaks ZONOS on its CPU
ZONOS_BUILD=${FALLBACK_ZONOS_BUILD:-}       # this box's AVX2 CPU build (bin/zonos3-server + lib/)
ZONOS_GGUF=${FALLBACK_ZONOS_GGUF:-}         # this box's zonos3 gguf/ directory

sync_voice_packs() {
    # Voice packs (antigua_core/voices.py): the backup's prompt has
    # {{persona:...}} slots. With ZONOS on the backup, the speaker embeddings
    # too, so a failover speaks in every pack's own voice. Never the recordings.
    [ -d /etc/antigua/voices ] || return 0
    ssh "$HOST" "mkdir -p /etc/antigua/voices"
    local emb=()
    [ -n "$ZONOS_DIR" ] && emb=(--include='*.embedding.npy')
    # --delete: a removed voice goes from the backup too (only these files).
    rsync -az --delete --chmod=D700,F600 --include='*/' --include='voice.yaml' --include='persona.md' \
        --include='lines.yaml' "${emb[@]}" --exclude='*' --prune-empty-dirs /etc/antigua/voices/ "$HOST:/etc/antigua/voices/"
    park_stale_cache
}

park_stale_cache() {
    # The fallback caches replies by text (+ voice id for non-default voices), not
    # by sound: when the house voice's sound or the engine changes, park the old
    # clips, or a failover replays them in the old voice (2026-12-07).
    local stamp
    stamp=$(cd "$REPO/server" && ZONOS="$ZONOS_DIR" "$REPO/venv/bin/python3" -c '
import hashlib, json, os, sys
from pathlib import Path
from antigua_core import voices
d = voices.default()
h = hashlib.sha256(json.dumps([d.id, bool(os.environ["ZONOS"]),
    {l: [s.controls, s.conditions, s.tilt_db] for l, s in d.sound.items()}], sort_keys=True).encode())
for s in d.sound.values():
    h.update(Path(s.embedding).read_bytes())
print(h.hexdigest()[:16])' 2>/dev/null) || return 0
    ssh "$HOST" "f=$DEST/audio_out/.house_voice; [ \"\$(cat \$f 2>/dev/null)\" = $stamp ] && exit 0; \
        d=$DEST/tts_cache_parked/\$(date +%Y%m%d-%H%M%S); mkdir -p \$d $DEST/audio_out; \
        find $DEST/audio_out -maxdepth 1 -name 'cache_*.wav' -exec mv -t \$d {} +; \
        echo $stamp > \$f; echo \"parked the old voice's replies in \$d\""
}

install_zonos() {
    # ZONOS3-Mini on the backup's CPU (server/antigua-zonos-cpu.service), and the
    # backup TTS pointed at it. Kokoro still speaks when ZONOS fails or is slow.
    [ -n "$ZONOS_DIR" ] || return 0
    : "${ZONOS_BUILD:?set FALLBACK_ZONOS_BUILD in deploy.env}" "${ZONOS_GGUF:?set FALLBACK_ZONOS_GGUF in deploy.env}"
    ssh "$HOST" "mkdir -p $ZONOS_DIR/bin $ZONOS_DIR/lib $ZONOS_DIR/gguf"
    $RSYNC "$ZONOS_BUILD/bin/zonos3-server" "$HOST:$ZONOS_DIR/bin/"
    $RSYNC -l "$ZONOS_BUILD/lib/" "$HOST:$ZONOS_DIR/lib/"
    $RSYNC "$ZONOS_GGUF/backbone-ptq.gguf" "$ZONOS_GGUF/zac-keep2.gguf" "$ZONOS_GGUF/steer.gguf" \
        "$ZONOS_GGUF/spk-encoder.gguf" "$HOST:$ZONOS_DIR/gguf/"
    "$REPO/venv/bin/python3" "$REPO/server/scripts/render_unit.py" --zonos-dir "$ZONOS_DIR" \
        "$SRC/server/antigua-zonos-cpu.service" | ssh "$HOST" "cat > /etc/systemd/system/antigua-zonos.service"
    # The TTS server imports antigua_core.voices (packs) from the fallback's tree;
    # its short-reply checker (faster-whisper tiny) and PyYAML go in its venv.
    ssh "$HOST" "mkdir -p /etc/systemd/system/antigua-tts.service.d && cat > /etc/systemd/system/antigua-tts.service.d/50-zonos.conf" <<UNIT
[Unit]
Wants=antigua-zonos.service
After=antigua-zonos.service

[Service]
Environment=ZONOS_URL=http://127.0.0.1:5510/v2/generate
Environment=PYTHONPATH=$DEST/server
Environment=ZONOS_SHORT_DIR=$TTS_DIR/tts_cache_zonos_short
# CPU takes ~0.65x real time: wait longer than the primary's 6 s, under the
# fallback server's 20 s TTS timeout (Kokoro needs the rest).
Environment=ZONOS_TIMEOUT_S=14
Environment=ZONOS_SHORT_BUDGET_S=4
# Yes/no questions render two takes side by side on the primary's GPU; on this
# CPU that would double the wait, so the backup speaks the one take.
Environment=ZONOS_QUESTION_RISE=0
UNIT
    ssh "$HOST" "uv pip install -q --python $TTS_DIR/venv-tts/bin/python3 'pyyaml>=6' 'faster-whisper==1.2.1' && \
        systemctl daemon-reload && systemctl enable -q antigua-zonos && systemctl restart antigua-zonos"
}

# The systemd sandbox, as on the primary: 30-hardening.conf for every service,
# and 35-server-hardening.conf (no capabilities, read-only system) for the
# server itself. In place before anything restarts. Still root.
install_sandbox() {
    for unit in antigua-fallback kitchen-bridge-standby antigua-tts antigua-zonos; do
        ssh "$HOST" "mkdir -p /etc/systemd/system/$unit.service.d && \
            cat > /etc/systemd/system/$unit.service.d/30-hardening.conf" < "$SRC/server/30-hardening.conf"
    done
    $RENDER "$SRC/server/35-server-hardening.conf" \
        | ssh "$HOST" "cat > /etc/systemd/system/antigua-fallback.service.d/35-server-hardening.conf"
    # A checkout inside a private home directory (mode 700, another owner)
    # can't be reached by a root without capabilities: give back only the
    # one that reads and traverses directories, never writes.
    local d=/etc/systemd/system/antigua-fallback.service.d/36-traverse-home.conf
    ssh "$HOST" "if [ \$(( 0\$(stat -c %a \$(dirname $DEST)) & 1 )) -eq 0 ]; then
            printf '[Service]\nCapabilityBoundingSet=CAP_DAC_READ_SEARCH\n' > $d
        else rm -f $d; fi"
    ssh "$HOST" "systemctl daemon-reload"
}

smoke_test() {
    # The fallback answers /health (idle is fine) and runs the code we sent.
    for _ in $(seq 1 30); do
        ssh "$HOST" "curl -sf -o /dev/null http://127.0.0.1:9394/health" && break
        sleep 2
    done
    local want got
    want=$(cd "$SRC/server" && "$REPO/venv/bin/python3" -c 'from antigua_core.failover import code_digest; print(code_digest())')
    got=$(ssh "$HOST" "curl -sf http://127.0.0.1:9394/health" | "$REPO/venv/bin/python3" -c 'import json,sys; print(json.load(sys.stdin).get("code"))') \
        || { echo "smoke test FAILED — fallback /health not answering; see journalctl -u antigua-fallback on $HOST" >&2; exit 1; }
    [ "$got" = "$want" ] \
        || { echo "smoke test FAILED — backup reports code $got, expected $want" >&2; exit 1; }
    echo "smoke test: fallback healthy, code $got ($REV)"
}

# Household shortcuts and the ambient sound loops (git-ignored, built by
# server/scripts/fetch_ambient_sounds.py): the backup plays "rain sounds" too.
sync_shortcuts_and_sounds() {
    if [ -f "$REPO/server/config/shortcuts.yaml" ]; then
        rsync -az --chmod=F600 "$REPO/server/config/shortcuts.yaml" "$HOST:$DEST/server/config/"
    fi
    if [ -d "$REPO/data/ambient" ]; then
        ssh "$HOST" "mkdir -p $DEST/data/ambient"
        rsync -az --delete --exclude '*.part.ogg' "$REPO/data/ambient/" "$HOST:$DEST/data/ambient/"
    fi
}

if [ "$VOICES_ONLY" = 1 ]; then
    sync_voice_packs
    ssh "$HOST" "systemctl restart antigua-tts && systemctl is-active antigua-tts"
    exit 0
fi

if [ "$CORE_ONLY" = 1 ]; then
    $RSYNC --delete --exclude __pycache__ "$SRC/server/antigua_core/" "$HOST:$DEST/server/antigua_core/"
    $RSYNC --delete "$SRC/server/static_audio/" "$HOST:$DEST/server/static_audio/"
    $RSYNC "$SRC/server/antigua.py" "$SRC/server/antigua_fallback_server.py" "$HOST:$DEST/server/"
    # The unit names the entry point, so it ships with the code.
    $RENDER "$SRC/server/antigua-fallback.service" | ssh "$HOST" "cat > /etc/systemd/system/antigua-fallback.service"
    install_sandbox
    $RSYNC --chmod=F600 "$REPO/server/config/server.yaml" "$REPO/server/config/system_prompt.txt" "$HOST:$DEST/server/config/"
    sync_shortcuts_and_sounds
    sync_voice_packs
    ssh "$HOST" "systemctl restart antigua-fallback"
    smoke_test
    exit 0
fi

ssh "$HOST" "mkdir -p $DEST/server/config $DEST/server/mcp $DEST/kitchen-mic/bridge $DEST/data $DEST/logs"

$RSYNC --delete --exclude __pycache__ "$SRC/server/antigua_core/" "$HOST:$DEST/server/antigua_core/"
$RSYNC --delete "$SRC/server/static_audio/" "$HOST:$DEST/server/static_audio/"
$RSYNC "$SRC/server/antigua.py" "$SRC/server/antigua_fallback_server.py" "$HOST:$DEST/server/"
rsync -az --chmod=F600 "$REPO/server/config/server.yaml" "$REPO/server/config/system_prompt.txt" "$HOST:$DEST/server/config/"
sync_voice_packs
sync_shortcuts_and_sounds
# MCP servers: pinned venv built on the box; secrets (GOVEE_API_KEY) copied
# from this machine's untracked mcp.env so the fallback can take over lights.
$RSYNC "$SRC/server/mcp/requirements.txt" "$SRC/server/mcp/requirements-atv.txt" \
    "$SRC/server/mcp/setup.sh" "$HOST:$DEST/server/mcp/"
ssh "$HOST" "$DEST/server/mcp/setup.sh"
# Home + favorite addresses for drive times — private, so 600 like mcp.env.
if [ -f "$REPO/server/config/places.yaml" ]; then
    rsync -az --chmod=F600 "$REPO/server/config/places.yaml" "$HOST:$DEST/server/config/"
fi
if [ -f "$REPO/server/config/mcp.env" ]; then
    rsync -az --chmod=F600 "$REPO/server/config/mcp.env" "$HOST:$DEST/server/config/"
else
    echo "warning: server/config/mcp.env missing — Govee will be LAN-only on the fallback" >&2
fi
# Movie keys (TMDB, OMDb, API Cinéma), root-only like the primary's.
if [ -f /etc/antigua/media.env ]; then
    ssh "$HOST" "mkdir -p /etc/antigua && chmod 700 /etc/antigua"
    rsync -az --chmod=F600 /etc/antigua/media.env "$HOST:/etc/antigua/media.env"
fi
# Apple TV pairing credentials: pairing is per client device ID stored in the
# file, so a copy lets the fallback control the Apple TV without re-pairing.
if [ -f "$REPO/server/config/pyatv.conf" ]; then
    rsync -az --chmod=F600 "$REPO/server/config/pyatv.conf" "$HOST:$DEST/server/config/"
else
    echo "warning: server/config/pyatv.conf missing — Apple TV unpaired on the fallback" >&2
fi
$RSYNC "$SRC/kitchen-mic/bridge/kitchen_bridge.py" "$SRC/kitchen-mic/bridge/requirements.txt" \
    "$HOST:$DEST/kitchen-mic/bridge/"
rsync -az --ignore-existing "$REPO/data/memories.json" "$REPO/data/lists.json" "$HOST:$DEST/data/" 2>/dev/null || true
# The primary owns the household file (the fallback only reads it), so it's
# always overwritten; the 5-minute cron keeps it current between deploys.
rsync -az "$REPO/data/household_memory.yaml" "$HOST:$DEST/data/" 2>/dev/null || true
# The offline cookbook (recipe.Cookbook): popular recipes stored on the
# primary, so recipes still work here during an outage, web or no web.
rsync -az "$REPO/data/cookbook/" "$HOST:$DEST/data/cookbook/" 2>/dev/null || true

# Standby bridge config: the primary's (device PSK, MQTT, reply output),
# pointed at this box and told to stand by for the primary — unless the
# primary's GPU is lent out (/etc/antigua/gpu_lent): then the primary's own
# bridge is off and this one owns the reSpeaker even while the primary is up.
"$REPO/venv/bin/python3" - "$REPO/kitchen-mic/bridge/config.yaml" "$FALLBACK_WG_IP" "$PRIMARY_IP" <<'PY' \
    | ssh "$HOST" "cat > $DEST/kitchen-mic/bridge/config.yaml"
import os, sys, yaml
cfg = yaml.safe_load(open(sys.argv[1]))
me, primary = sys.argv[2], sys.argv[3]
lent = os.path.exists("/etc/antigua/gpu_lent")
cfg.update(
    run_on="backup (GPU lent: owns the mic)" if lent else "backup (standby)",
    server_url="http://localhost:9394/pipeline",
    wake_cue_url=f"http://{me}:9394/audio/wake_cue.wav",
    standby_for_host="" if lent else primary,
)
cfg.pop("fallback_server_url", None)
print("# Generated by server/scripts/deploy_fallback.sh — edit the primary's config.yaml instead.")
print(yaml.safe_dump(cfg, sort_keys=False), end="")
PY

# venvs (first run only; delete one to rebuild it)
# Dependencies on every deploy, not only when the venv is new: a package
# added on the primary (websocket-client, ...) never reached an existing venv.
# The freeze taken first is the rollback: pip install -r <that file>.
STAMP=$(date +%Y%m%d-%H%M%S)
$RSYNC "$SRC/server/requirements.txt" "$HOST:$DEST/server/"
ssh "$HOST" "[ -x $DEST/venv/bin/python3 ] || python3 -m venv $DEST/venv; \
    $DEST/venv/bin/pip freeze > $DEST/venv-freeze-$STAMP.txt && \
    $DEST/venv/bin/pip install -q -r $DEST/server/requirements.txt"
ssh "$HOST" "$DEST/venv/bin/python3 -c 'from faster_whisper import WhisperModel; WhisperModel(\"tiny\", device=\"cpu\", compute_type=\"int8\")'"
ssh "$HOST" "[ -x $DEST/kitchen-mic/bridge/venv/bin/python3 ] || python3 -m venv $DEST/kitchen-mic/bridge/venv; \
    $DEST/kitchen-mic/bridge/venv/bin/pip freeze > $DEST/bridge-venv-freeze-$STAMP.txt && \
    $DEST/kitchen-mic/bridge/venv/bin/pip install -q -r $DEST/kitchen-mic/bridge/requirements.txt"
# openWakeWord's models aren't in the wheel; copy the ones this box already has.
OWW=$("$REPO/kitchen-mic/bridge/venv/bin/python3" -c 'import openwakeword, os; print(os.path.dirname(openwakeword.__file__))')
RDIR=$(ssh "$HOST" "$DEST/kitchen-mic/bridge/venv/bin/python3 -c 'import openwakeword, os; print(os.path.dirname(openwakeword.__file__))'")
rsync -az "$OWW/resources/models/" "$HOST:$RDIR/resources/models/"

# Its own SearXNG on localhost:8080: the primary's goes down with it, and
# search + recipes are needed most in an outage. Same settings (secret_key
# included) as the primary's.
ssh "$HOST" "mkdir -p $DEST/searxng/searxng"
$RSYNC "$SRC/searxng/docker-compose.yml" "$HOST:$DEST/searxng/"
rsync -az --chmod=F600 "$REPO/searxng/searxng/settings.yml" "$HOST:$DEST/searxng/searxng/"
ssh "$HOST" "cd $DEST/searxng && docker compose up -d"

install_sandbox

# Backup Kokoro TTS (antigua-tts.service, :5500) runs the primary's server script.
$RSYNC "$SRC/server/kokoro_tts_server_flask.py" "$HOST:$TTS_DIR/tts_server.py"
# Spanish names and places (names_es.py), beside it: tts_server.py imports it.
$RSYNC "$SRC/server/names_es.py" "$SRC/server/names_es_surnames.txt" "$SRC/server/names_es_places.txt" "$HOST:$TTS_DIR/"
# Local pronunciation fixes (git-ignored, e.g. names), same on both TTS hosts.
if [ -f /etc/antigua/tts_say.json ]; then
    ssh "$HOST" "mkdir -p /etc/antigua"
    rsync -az --chmod=F644 /etc/antigua/tts_say.json "$HOST:/etc/antigua/tts_say.json"
fi
install_zonos
ssh "$HOST" "systemctl restart antigua-tts"

# Units are rendered with @ANTIGUA_DIR@ = $DEST (server/scripts/render_unit.py).
for unit in server/antigua-fallback.service kitchen-mic/bridge/kitchen-bridge-standby.service \
        kitchen-mic/bridge/captures-prune.service kitchen-mic/bridge/captures-prune.timer; do
    $RENDER "$SRC/$unit" | ssh "$HOST" "cat > /etc/systemd/system/$(basename "$unit")"
done
# What it hears and says stays private, like on the primary: captures,
# replies, transcripts in logs and data/.
ssh "$HOST" "mkdir -p $DEST/audio_out $DEST/kitchen-mic/bridge/captures && \
    chmod -R go-rwx $DEST/data $DEST/logs $DEST/audio_out $DEST/kitchen-mic/bridge/captures && \
    chmod 700 $DEST/server/config && chmod 600 $DEST/kitchen-mic/bridge/config.yaml*"
# 7-day retention for what the standby bridge hears: captures and logs.
$RENDER "$SRC/server/antigua.logrotate" | ssh "$HOST" "cat > /etc/logrotate.d/antigua-fallback"
# The backup TTS logs every line it speaks into its own $TTS_DIR/logs: same
# privacy and retention.
ssh "$HOST" "mkdir -p $TTS_DIR/logs && chmod -R go-rwx $TTS_DIR/logs"
$REPO/venv/bin/python3 $REPO/server/scripts/render_unit.py --dir "$TTS_DIR" "$SRC/server/antigua.logrotate" \
    | ssh "$HOST" "cat > /etc/logrotate.d/antigua-tts"
ssh "$HOST" "systemctl daemon-reload && systemctl enable -q --now captures-prune.timer && \
    systemctl enable -q antigua-fallback kitchen-bridge-standby && \
    systemctl restart antigua-fallback kitchen-bridge-standby && systemctl is-active antigua-fallback kitchen-bridge-standby"

# Smoke test. A failure here means roll back: the venv freezes above and the
# previous code (rerun this script with --ref <the old rev>).
smoke_test
