"""进程树与磁盘采样（M1）。

macOS/Linux 用 ``ps``；Windows 用 Toolhelp32 进程表 + ``GetProcessMemoryInfo``
采样进程树 RSS（角色内存治理/指标不再在 Windows 上退化为 0）；磁盘采样在
Windows 仍跳过。supervisor 每个 tick 只采样一次进程表，再从同一快照派生所有
实例树，避免每实例重复采样。所有函数失败返回 None，绝不让监控线程崩溃。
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


def _sample_windows_table() -> ProcessTable | None:
    """Toolhelp32 process table + per-process working set (RSS in KiB)."""
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    handle = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not handle or handle == INVALID_HANDLE_VALUE:
        return None
    parents: dict[int, int] = {}
    children: dict[int, list[int]] = {}
    pids: list[int] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(handle, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            ppid = int(entry.th32ParentProcessID)
            if pid:
                parents[pid] = ppid
                pids.append(pid)
            ok = kernel32.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(handle)

    rss_kb: dict[int, int] = {}
    for pid in pids:
        children.setdefault(parents.get(pid, 0), []).append(pid)
        rss_kb[pid] = 0
        proc = kernel32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        if not proc:
            proc = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not proc:
            continue
        try:
            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            if psapi.GetProcessMemoryInfo(
                    proc, ctypes.byref(counters), counters.cb):
                rss_kb[pid] = int(counters.WorkingSetSize) // 1024
        finally:
            kernel32.CloseHandle(proc)
    if not rss_kb:
        return None
    return ProcessTable(rss_kb, children)


def sample_table() -> ProcessTable | None:
    """采样一次进程表；Windows 用 Win32 API，POSIX 用 ps，失败返回 None。"""
    if sys.platform.startswith("win"):
        try:
            return _sample_windows_table()
        except Exception:  # noqa: BLE001 —— telemetry 失败绝不影响监控线程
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
