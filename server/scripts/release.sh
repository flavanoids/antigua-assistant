#!/usr/bin/env bash
# Move the live checkout to a tested commit, restart, and check health.
#
# The services run from the live checkout (branch "live"), where the
# git-ignored state also lives: config, data, models, voice caches, venvs.
# Development happens in a separate worktree on "development", so an edit in
# progress never goes live by a restart. This script is the only way the
# live branch moves.
#
#   release.sh [<ref>]       fast-forward live to <ref> (default: development)
#   release.sh --rollback    put live back on the previous release tag
#   release.sh --status      show the live commit, its tag and any local edits
#
# Each release is tagged release-YYYYMMDD-HHMMSS. A release refuses to run when
# the live checkout has local changes to tracked files: commit them in the
# development worktree instead. The backup box is not touched; run
# deploy_fallback.sh from the live checkout afterwards (its drift alert asks).
set -euo pipefail

# The live checkout is the repository's main worktree (where .git lives).
LIVE_DIR="${ANTIGUA_LIVE_DIR:-$(cd "$(git -C "$(dirname "$0")" rev-parse --path-format=absolute --git-common-dir)/.." && pwd)}"
HEALTH_URL="${ANTIGUA_HEALTH_URL:-http://127.0.0.1:9393/health}"
SUDO=$([ "$(id -u)" -eq 0 ] || echo sudo)

git_live() { git -C "$LIVE_DIR" "$@"; }

die() {
  echo "release: $*" >&2
  exit 1
}

require_clean() {
  local dirty
  dirty=$(git_live status --porcelain --untracked-files=no)
  [ -z "$dirty" ] || die "the live checkout has local changes; commit them in the development worktree first:
$dirty"
}

wait_healthy() {
  local i
  for i in $(seq 1 60); do
    if curl -fsS -m 3 "$HEALTH_URL" 2>/dev/null | grep -q '"status": "ok"'; then
      echo "healthy after ${i}s"
      return 0
    fi
    sleep 1
  done
  return 1
}

# Restart what runs the code that changed between two commits. Docs, tests,
# CI and operator scripts are not loaded by any service.
restart() {
  local changed services=()
  changed=$(git_live diff --name-only "$1" "$2")
  grep -qE '^(server/(antigua_core|mcp|music|static_audio)/|server/[^/]+\.(py|txt)$|voices/)' \
    <<<"$changed" && services+=(antigua-server)
  grep -q '^kitchen-mic/bridge/' <<<"$changed" && services+=(kitchen-bridge)
  grep -q '^server/kokoro_tts_server_flask.py' <<<"$changed" && services+=(antigua-tts)
  if [ ${#services[@]} -eq 0 ]; then
    echo "no service code changed; nothing to restart"
    return 0
  fi
  echo "restarting: ${services[*]}"
  $SUDO systemctl restart "${services[@]}"
  wait_healthy || die "not healthy after 60 s; roll back with: $0 --rollback"
}

status() {
  echo "live:    $(git_live log -1 --format='%h %s')"
  echo "tag:     $(git_live describe --tags --match 'release-*' --exact-match 2>/dev/null || echo '(untagged)')"
  echo "pending: $(git_live rev-list --count live..development) commit(s) on development"
  git_live status --short --untracked-files=no
}

release() {
  local ref="$1" old new tag
  [ "$(git_live branch --show-current)" = live ] || die "$LIVE_DIR is not on the live branch"
  require_clean
  old=$(git_live rev-parse --short HEAD)
  new=$(git_live rev-parse --short "$ref^{commit}") || die "unknown ref: $ref"
  [ "$old" != "$new" ] || die "live is already at $new"
  git_live merge-base --is-ancestor HEAD "$new" || die "$ref is not ahead of live (no fast-forward)"

  # Tag what is live now, so the first release still has something to roll back to.
  git_live describe --tags --match 'release-*' --exact-match >/dev/null 2>&1 ||
    git_live tag "release-$(date +%Y%m%d-%H%M%S)-before" "$old"
  # Tag first, so a failure leaves live where it was.
  tag="release-$(date +%Y%m%d-%H%M%S)"
  while git_live rev-parse -q --verify "refs/tags/$tag" >/dev/null; do tag="$tag-1"; done
  git_live tag "$tag" "$new"
  git_live merge --ff-only --quiet "$new"
  echo "live: $old -> $new ($tag)"
  restart "$old" "$new"
}

rollback() {
  local prev="" old head t
  require_clean
  old=$(git_live rev-parse --short HEAD)
  head=$(git_live rev-parse HEAD)
  # Newest release tag behind the live commit.
  for t in $(git_live tag --list 'release-*' --sort=-creatordate --merged HEAD); do
    if [ "$(git_live rev-parse "$t^{commit}")" != "$head" ]; then
      prev=$t
      break
    fi
  done
  [ -n "$prev" ] || die "no earlier release tag to roll back to"
  git_live reset --hard --quiet "$prev"
  echo "live: rolled back to $prev ($(git_live log -1 --format='%h %s'))"
  restart "$old" HEAD
}

case "${1:-}" in
  --status) status ;;
  --rollback) rollback ;;
  -h | --help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//' ;;
  -*) die "unknown option: $1" ;;
  *) release "${1:-development}" ;;
esac
