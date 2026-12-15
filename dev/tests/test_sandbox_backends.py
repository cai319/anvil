"""沙箱后端（M0）：Host 进程组回收、Windows launcher 命令构建、launcher 解析。"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import time

import pytest

from anvil.sandbox.backends.host import HostBackend
from anvil.sandbox.backends.windows_job import WindowsJobBackend
from anvil.sandbox.errors import SandboxUnavailable
from anvil.sandbox.launcher import _parse
from anvil.sandbox.ports import SpawnRequest


def _wait_gone(pid: int, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return True
        time.sleep(0.1)
    return False


def test_host_backend_spawns_with_binary_pipes(tmp_path):
    backend = HostBackend()
    req = SpawnRequest(
        executable=sys.executable,
        args=["-c", "import sys; print('hello', flush=True); sys.stdin.read()"],
        cwd=str(tmp_path),
        env=dict(os.environ),
    )
    sp = backend.spawn_persistent(req)
    try:
        assert sp.native_handle and sp.native_handle.startswith("pg:")
        line = sp.popen.stdout.readline()
        assert b"hello" in line
    finally:
        backend.kill(sp.popen, graceful=True)
    assert sp.popen.poll() is not None


def test_host_backend_kills_process_group(tmp_path):
    """根进程与它的子进程必须一起被回收，不能留下孤儿。"""
    backend = HostBackend()
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    req = SpawnRequest(
        executable=sys.executable, args=["-c", script],
        cwd=str(tmp_path), env=dict(os.environ),
    )
    sp = backend.spawn_persistent(req)
    try:
        child_pid = int(sp.popen.stdout.readline().strip())
        backend.kill(sp.popen, graceful=False)
        assert sp.popen.poll() is not None
        assert _wait_gone(child_pid)
    finally:
        try:
            sp.popen.kill()
        except Exception:  # noqa: BLE001
            pass


def test_windows_backend_uses_absolute_launcher_script(monkeypatch):
    captured: dict = {}

    class FakeProc:
        pid = 4321
        stdin = None
        stdout = None
        stderr = None

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(
        "anvil.sandbox.backends.windows_job.subprocess.Popen", fake_popen)
    req_env = {"PATH": "x"}
    req = SpawnRequest(
        executable="claude.exe", args=["--print", "--session-id", "sid"],
        cwd="C:\\work", env=req_env, instance_id="sbi_test",
    )
    sp = WindowsJobBackend().spawn_persistent(req)

    cmd = captured["cmd"]
    # 源码/pip 安装：以绝对脚本路径启动 launcher，任务 cwd 里无需 import anvil。
    assert cmd[0] == sys.executable
    assert os.path.isabs(cmd[1])
    assert cmd[1].endswith("launcher.py")
    assert os.path.isfile(cmd[1])
    assert "-m" not in cmd
    assert cmd[2] == "Local\\anvil-sbx-sbi_test"
    assert cmd[3:7] == ["--pids", "256", "--rss-mib", "4096"]
    assert cmd[-5:] == ["--", "claude.exe", "--print", "--session-id", "sid"]
    assert captured["kwargs"]["cwd"] == "C:\\work"
    assert captured["kwargs"]["stdin"] is subprocess.PIPE
    assert captured["kwargs"]["stdout"] is subprocess.PIPE
    assert captured["kwargs"]["stderr"] is subprocess.STDOUT
    assert sp.native_handle == "Local\\anvil-sbx-sbi_test"
    # 后端只读取 req.env，不能就地改写调用方传入的环境契约。
    assert req.env == {"PATH": "x"}


@pytest.mark.parametrize("attr,value", [("frozen", True), ("_MEIPASS", "/tmp/_MEI")])
def test_windows_backend_frozen_raises_sandbox_unavailable(
        monkeypatch, attr, value):
    spawned: list = []
    monkeypatch.setattr(
        "anvil.sandbox.backends.windows_job.subprocess.Popen",
        lambda *a, **kw: spawned.append(a))
    monkeypatch.setattr(sys, attr, value, raising=False)
    req = SpawnRequest(
        executable="claude.exe", args=[], cwd="C:\\work", env={"PATH": "x"},
    )
    with pytest.raises(SandboxUnavailable, match="源码/Python"):
        WindowsJobBackend().spawn_persistent(req)
    assert spawned == []  # 冻结包不得静默启动第二个 server


def test_windows_backend_real_launcher_runs_from_unrelated_cwd(tmp_path):
    """回归：从任务 cwd 以绝对脚本路径真实启动 launcher，目标输出可达。"""
    unrelated = tmp_path / "unrelated-probe"
    unrelated.mkdir()
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    script = (
        "import os\n"
        "print('LAUNCHER_TARGET_OK', os.getcwd(), flush=True)\n"
    )
    req = SpawnRequest(
        executable=sys.executable, args=["-c", script],
        cwd=str(unrelated), env=env,
    )
    backend = WindowsJobBackend()
    sp = backend.spawn_persistent(req)
    try:
        # communicate(timeout=...) 防止 launcher 异常时测试永久挂在 readline。
        raw, _ = sp.popen.communicate(timeout=10)
        line = raw.decode("utf-8", "replace").splitlines()[0]
        assert sp.popen.returncode == 0
        assert "LAUNCHER_TARGET_OK" in line
        reported_cwd = line.split(" ", 1)[1].strip()
        assert pathlib.Path(reported_cwd).resolve() == unrelated.resolve()
    finally:
        backend.kill(sp.popen, graceful=True)


def test_launcher_parse():
    job, pids, rss, cmd = _parse(
        ["Local\\anvil-sbx-x", "--pids", "128", "--rss-mib", "2048", "--",
         "/usr/bin/true", "arg"])
    assert job == "Local\\anvil-sbx-x"
    assert pids == 128
    assert rss == 2048
    assert cmd == ["/usr/bin/true", "arg"]
