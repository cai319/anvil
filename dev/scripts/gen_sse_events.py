"""Generate the frontend SSE discriminated union from the backend contract.

用法（dev/ 目录）：
    .venv/bin/python scripts/gen_sse_events.py [输出路径]

默认写入 dev/frontend/src/api/sseEvents.generated.ts。该文件已提交，前端无需
Python 即可构建；``tests/test_sse_event_contract.py`` 会在它与后端模型不一致
时失败。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def main(argv: list[str]) -> int:
    from anvil.sse_events import render_frontend_ts

    target = (
        Path(argv[1])
        if len(argv) > 1
        else Path(__file__).resolve().parents[1]
        / "frontend"
        / "src"
        / "api"
        / "sseEvents.generated.ts"
    )
    target.write_text(render_frontend_ts(), encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
