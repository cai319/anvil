"""Generate the published event catalog from the backend contract (#231).

用法（dev/ 目录）：
    python scripts/gen_event_catalog.py [输出路径]

默认写入 dev/contracts/event_catalog.json。该文件已提交；后端用
``anvil.event_catalog`` 作为唯一事实来源，``tests/test_event_catalog_contract.py``
会在 JSON 与模块不一致时失败。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def main(argv: list[str]) -> int:
    from anvil.event_catalog import write_catalog

    target = Path(argv[1]) if len(argv) > 1 else None
    print(f"wrote {write_catalog(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
