#!/usr/bin/env bash
# Blue/green upgrade helper for the PyInstaller onedir distribution.
#
# Usage:
#   dev/scripts/upgrade_dist.sh <new-anvil-dist> <current-anvil-dist> [data-dir]
#
# The backend must be stopped first. The script backs up the data directory,
# swaps the distribution directories, runs `anvil upgrade --migrate`, and
# restores the previous distribution if migration fails.
set -euo pipefail

NEW_DIST=${1:?new anvil-dist directory}
OLD_DIST=${2:?current anvil-dist directory}
DATA_DIR=${3:-$(dirname "$OLD_DIST")/data}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

if [[ ! -x "$NEW_DIST/anvil" || ! -x "$NEW_DIST/anvil-server" ]]; then
  echo "error: $NEW_DIST must contain anvil and anvil-server" >&2
  exit 2
fi
if [[ ! -d "$OLD_DIST" ]]; then
  echo "error: current distribution not found: $OLD_DIST" >&2
  exit 2
fi
if [[ ! -d "$DATA_DIR" ]]; then
  echo "error: data directory not found: $DATA_DIR" >&2
  exit 2
fi
if curl -fsS --max-time 2 http://127.0.0.1:7317/api/v1/control/freeze >/dev/null 2>&1; then
  echo "error: backend is still running; stop it before upgrading" >&2
  exit 3
fi

BACKUP_DIR="$DATA_DIR/backups"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR" 2>/dev/null || true
BACKUP="$BACKUP_DIR/upgrade-$STAMP.tgz"
tar -czf "$BACKUP" -C "$DATA_DIR" .
echo "backup: $BACKUP"

OLD_SAVED="$OLD_DIST.pre-upgrade-$STAMP"
mv "$OLD_DIST" "$OLD_SAVED"
mv "$NEW_DIST" "$OLD_DIST"

if ! ANVIL_DATA_DIR="$DATA_DIR" "$OLD_DIST/anvil" upgrade --migrate; then
  echo "error: migration failed; restoring previous distribution" >&2
  rm -rf "$OLD_DIST"
  mv "$OLD_SAVED" "$OLD_DIST"
  echo "data backup retained: $BACKUP" >&2
  exit 1
fi

echo "upgrade complete; previous distribution kept at $OLD_SAVED"
echo "next: start $OLD_DIST/anvil-server, then verify the UI and runtime canaries"
