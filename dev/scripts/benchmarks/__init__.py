"""v1.70 performance / observability harness (M0 baseline facility).

Scripts are run from ``dev/`` with ``python -m scripts.benchmarks.<tool>``.
This package makes the backend importable without installing the project.
"""
from __future__ import annotations

import sys
from pathlib import Path

_DEV_ROOT = Path(__file__).resolve().parents[2]
_BACKEND = _DEV_ROOT / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))
