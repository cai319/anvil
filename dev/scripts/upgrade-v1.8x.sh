#!/usr/bin/env bash
# One-command Anvil v1.7x -> v1.8x upgrade wrapper.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python="${PYTHON:-python3}"
exec "$python" "$here/upgrade_to_v1_8x.py" "$@"
