"""Generate the frontend status vocabulary from the backend single source.

用法（dev/ 目录）：
    .venv/bin/python scripts/gen_status_vocab.py [输出路径]

默认写入 dev/frontend/src/generated/statusVocabulary.ts。该文件已提交，前端
无需 Python 即可构建；`tests/test_status_vocab.py` 会在它与后端词表不一致时
失败。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def main(argv: list[str]) -> int:
    from anvil.status_vocab_gen import write_agentcli_py, write_frontend_ts

    target = write_frontend_ts(Path(argv[1]) if len(argv) > 1 else None)
    print(f"wrote {target}")
    if len(argv) <= 1:
        cli_target = write_agentcli_py()
        print(f"wrote {cli_target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
