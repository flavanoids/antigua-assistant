#!/usr/bin/env bash
# Switch the primary's voice between ZONOS3 (front voice, Kokoro as fallback) and
# plain Kokoro. Primary only: the backup never runs ZONOS.
#   tts_engine.sh status | zonos | kokoro
# Each engine's cached reply clips (audio_out/cache_*.wav) are parked in
# tts_cache_<engine>/ while the other one is live, so a switch never replays the
# old voice and switching back is instant.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
DROPIN=/etc/systemd/system/antigua-tts.service.d/50-zonos.conf
PARKED=$ROOT/server/config/50-zonos.conf.off

live() { [[ -f $DROPIN ]] && echo zonos || echo kokoro; }

swap_cache() {   # $1 = engine going out, $2 = engine coming in
    mkdir -p "$ROOT/tts_cache_$1" "$ROOT/tts_cache_$2"
    find "$ROOT/audio_out" -maxdepth 1 -name 'cache_*.wav' -exec mv -t "$ROOT/tts_cache_$1" {} +
    find "$ROOT/tts_cache_$2" -maxdepth 1 -name 'cache_*.wav' -exec mv -t "$ROOT/audio_out" {} +
}

wait_health() {
    for _ in $(seq 1 60); do curl -sf localhost:5500/health >/dev/null && return; sleep 0.5; done
    echo "antigua-tts did not come back: journalctl -u antigua-tts" >&2; exit 1
}

case "${1:-status}" in
  status)
    echo "live: $(live)   antigua-zonos: $(systemctl is-active antigua-zonos || true)"
    curl -s localhost:5500/health | python3 -c 'import json,sys; print("front:", json.load(sys.stdin).get("front"))' ;;
  kokoro)
    [[ $(live) == kokoro ]] && { echo "already kokoro"; exit 0; }
    mv "$DROPIN" "$PARKED"
    systemctl daemon-reload; systemctl restart antigua-tts; wait_health
    swap_cache zonos kokoro
    systemctl disable --now antigua-zonos   # frees ~0.6 GB of VRAM
    echo "now: kokoro" ;;
  zonos)
    [[ $(live) == zonos ]] && { echo "already zonos"; exit 0; }
    [[ -f $PARKED ]] || { echo "no parked drop-in at $PARKED" >&2; exit 1; }
    systemctl enable --now antigua-zonos
    for _ in $(seq 1 40); do curl -sf localhost:5510/v2/capabilities >/dev/null && break; sleep 0.5; done
    mv "$PARKED" "$DROPIN"
    systemctl daemon-reload; systemctl restart antigua-tts; wait_health
    swap_cache kokoro zonos
    echo "now: zonos" ;;
  *) echo "usage: $0 status|zonos|kokoro" >&2; exit 2 ;;
esac
