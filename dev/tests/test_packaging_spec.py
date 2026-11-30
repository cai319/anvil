"""打包资源守卫：PyInstaller 分发必须带上运行时需要的非 Python 文件。

提示词模板、运行时 YAML、沙箱镜像、工具目录和前端 dist 都不是 Python 模块，
PyInstaller 不会自动收集；缺任何一个都会让安装包启动或前端页面失败。
"""
from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
SPEC = PACKAGING / "anvil.spec"


def test_packaging_bundles_resources_and_build_deps():
    text = SPEC.read_text(encoding="utf-8")
    required = (
        'backend" / "anvil" / "prompts',
        'backend" / "anvil" / "runtimes',
        'backend" / "anvil" / "sandbox" / "images',
        'backend" / "anvil" / "tools.yaml',
        'frontend" / "dist',
    )
    for fragment in required:
        assert fragment in text, f"anvil.spec 缺少打包资源：{fragment}"

    windows = (PACKAGING / "build.bat").read_text(encoding="utf-8")
    assert "pywin32" in windows
    assert "npm install --include=dev" in windows
    unix = (PACKAGING / "build.sh").read_text(encoding="utf-8")
    assert "npm install --include=dev" in unix
