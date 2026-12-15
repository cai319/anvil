"""进程树与磁盘采样（M1）。

macOS/Linux 用 ``ps``；Windows 由 Job Object 硬限资源，supervisor 跳过采样。
supervisor 每个 tick 只采样一次进程表，再从同一快照派生所有实例树，
避免每实例 fork 一次 ``ps``。
所有函数失败返回 None，绝不让监控线程崩溃。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_PS_TABLE_CMD = ["ps", "-axo", "pid=,ppid=,rss="]


class ProcessTable:
    """单个进程表快照；从同一份快照派生任意根进程的进程树。"""

    def __init__(self, rss_kb: dict[int, int],
                 children: dict[int, list[int]]) -> None:
        self._rss_kb = rss_kb
        self._children = children

    def _tree_totals(self, root_pid: int) -> tuple[int, int] | None:
        if root_pid not in self._rss_kb:
            return None
        seen: set[int] = set()
        stack = [root_pid]
        total_kb = 0
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            total_kb += self._rss_kb.get(pid, 0)
            stack.extend(self._children.get(pid, []))
        return total_kb, len(seen)

    def tree(self, root_pid: int) -> dict | None:
        """返回 {rss_mib, pids}；根进程不在快照中返回 None。"""
        totals = self._tree_totals(root_pid)
        if totals is None:
            return None
        total_kb, pids = totals
        return {"rss_mib": int(total_kb / 1024), "pids": pids}

    def tree_rss_bytes(self, root_pid: int) -> int | None:
        """返回进程树常驻内存字节数；根进程不在快照中返回 None。"""
        totals = self._tree_totals(root_pid)
        if totals is None:
            return None
        total_kb, _pids = totals
        return int(total_kb) * 1024


def sample_table() -> ProcessTable | None:
    """采样一次进程表；非 POSIX 或采样失败返回 None。"""
    if sys.platform.startswith("win"):
        return None
    try:
        out = subprocess.run(
            _PS_TABLE_CMD,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=5).stdout
    except Exception:  # noqa: BLE001
        return None
    rss: dict[int, int] = {}
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            pid, ppid, kb = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        rss[pid] = kb
        children.setdefault(ppid, []).append(pid)
    return ProcessTable(rss, children)


def sample_tree(root_pid: int) -> dict | None:
    """返回 {rss_mib, pids}；非 POSIX 或采样失败返回 None。

    单实例使用；supervisor 应调用 ``sample_table`` 一次并把快照复用于所有实例。
    """
    table = sample_table()
    if table is None:
        return None
    return table.tree(root_pid)


def disk_mib(path: str | None) -> int | None:
    """目录占用（MiB）；超时/失败返回 None。"""
    if not path or sys.platform.startswith("win"):
        return None
    if not Path(path).exists():
        return None
    try:
        out = subprocess.run(
            ["du", "-sk", path], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=8).stdout
        first = out.splitlines()[0].split() if out else []
        if not first:
            return None
        return int(int(first[0]) / 1024)
    except Exception:  # noqa: BLE001
        return None
