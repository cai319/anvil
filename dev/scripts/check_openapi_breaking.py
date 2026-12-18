#!/usr/bin/env python3
"""CI entry point for OpenAPI additive/breaking classification (#485).

See ``scripts/openapi_compat.py`` for rules and approval format.
"""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from openapi_compat import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
