"""Generate docs/CONFIG.md from the typed config/feature registry.

用法（从仓库根或 dev/ 目录）：
    python dev/scripts/gen_config_docs.py
    python dev/scripts/gen_config_docs.py --check

默认写入 docs/CONFIG.md；--check 只校验已提交文件与 registry 一致。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "dev" / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TARGET = ROOT / "docs" / "CONFIG.md"


def render() -> str:
    from anvil.config_registry import render_config_doc

    return render_config_doc()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="fail when docs/CONFIG.md differs from the registry")
    parser.add_argument("--output", type=Path, default=TARGET)
    args = parser.parse_args(argv)
    expected = render()
    target: Path = args.output
    if args.check:
        if not target.exists():
            print(f"{target} is missing; run gen_config_docs.py")
            return 1
        actual = target.read_text(encoding="utf-8")
        if actual != expected:
            print(f"{target} is out of date; run: python dev/scripts/gen_config_docs.py")
            return 1
        print(f"{target} is up to date")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(expected, encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
