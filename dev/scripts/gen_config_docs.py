#!/usr/bin/env python3
"""Generate or drift-check CONFIG.md (#485/#471).

The document is rendered from the typed registry in
``dev/backend/anvil/config_registry.py`` (with #485's JSON owner registry
kept for validation and fallback on synthetic sources).
"""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from config_docs import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
