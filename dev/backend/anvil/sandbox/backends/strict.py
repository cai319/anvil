"""严格档 runner 选择：Windows 使用 WSL2 直跑，其它平台用 Docker/Podman。"""
from __future__ import annotations

import platform


def select_runner():
    """返回 (runner, available, detail)。不可用时仍返回直接 WSL runner。"""
    if platform.system() == "Windows":
        from .wsl_direct import WSLDirectRunner

        runner = WSLDirectRunner()
        ok, detail = runner.available()
        return runner, ok, detail
    from .docker import DockerRunner

    runner = DockerRunner()
    ok, detail = runner.available()
    return runner, ok, detail
