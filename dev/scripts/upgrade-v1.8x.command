#!/usr/bin/env bash
# macOS double-click wrapper.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
"$here/upgrade-v1.8x.sh" "$@"
