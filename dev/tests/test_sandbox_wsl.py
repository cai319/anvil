"""Windows 严格档（WSL2 直跑）：命令契约、路径翻译、tar 安全解包。"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tarfile

import pytest

from anvil.sandbox import jobs
from anvil.sandbox.backends import strict, wsl_direct


def _tar(entries) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for entry in entries:
            name, data = entry[0], entry[1]
            kind = entry[2] if len(entry) > 2 else "file"
            info = tarfile.TarInfo(name)
            if kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = data.decode() if isinstance(data, bytes) else data
                info.size = 0
                tar.addfile(info)
                continue
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                info.size = 0
                tar.addfile(info)
                continue
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _spec(network="none") -> dict:
    return jobs.parse_spec({
        "network": network,
        "phases": {"run": [{"name": "poc", "cmd": "true"}]},
    })


def test_direct_script_hides_mnt_and_runs_as_nobody():
    script = wsl_direct.build_direct_script(
        spec=_spec("none"), src="/mnt/d/src", job="/mnt/d/job",
        job_root="/var/lib/anvil/jobs/j")
    assert "mount --bind \"$SRC\" /src" in script
    assert "remount,bind,ro /src" in script
    assert "mount --bind \"$JOB\" /job" in script
    assert "remount,bind,ro /job" in script
    assert "mount -t tmpfs -o size=16m tmpfs /mnt" in script
    assert "setpriv --reuid=65534 --regid=65534" in script
    assert "ANVIL_SKIP_FULL_COPY=1" in script
    assert "unshare" in script and "--mount" in script and "--pid" in script
    assert "--kill-child" in script
    assert "prlimit" in script and "timeout" in script
    assert "setsid --wait" in script
    assert 'echo $$ > "$JOB_ROOT/pid"' in script
    assert "/job/job.sh" in script


def test_direct_script_never_unshares_network_or_copies_source():
    script = wsl_direct.build_direct_script(
        spec=_spec("none"), src="/mnt/d/src", job="/mnt/d/job",
        job_root="/var/lib/anvil/jobs/j")
    assert "--unshare-net" not in script
    assert "bwrap" not in script
    assert "cp -a" not in script
    assert "/mnt/c" not in script


def test_wsl_cmd_uses_exec_after_distro_and_user(monkeypatch):
    monkeypatch.setattr(wsl_direct, "_wsl_exe", lambda: "wsl.exe")
    cmd = wsl_direct._wsl_cmd(
        ["bash", "-c", 'printf %s "$c"'], user="root", distro="Ubuntu")
    assert cmd == [
        "wsl.exe", "-d", "Ubuntu", "-u", "root",
        "--exec", "bash", "-c", 'printf %s "$c"']
    assert cmd.index("--exec") > cmd.index("-u")


def test_safe_extract_tar_accepts_regular_files(tmp_path):
    # 实际导出来自 `tar -C /out .`，成员形如 ./a.txt，不带 /out 前缀。
    data = _tar([("a.txt", b"ok"), ("sub/b.txt", b"two")])
    wsl_direct.safe_extract_tar(data, tmp_path / "out", max_bytes=100)
    assert (tmp_path / "out" / "a.txt").read_bytes() == b"ok"
    assert (tmp_path / "out" / "sub" / "b.txt").read_bytes() == b"two"


def test_safe_extract_tar_accepts_root_dir_entry(tmp_path):
    # GNU tar 对 `.` 打包时首个成员是 `./`；它是得到允许的根目录条目。
    data = _tar([(".", b"", "dir"), ("./a.txt", b"ok")])
    wsl_direct.safe_extract_tar(data, tmp_path / "out", max_bytes=100)
    assert (tmp_path / "out" / "a.txt").read_bytes() == b"ok"


def test_safe_extract_tar_accepts_real_dot_archive(tmp_path):
    tar_exe = shutil.which("tar")
    if not tar_exe:
        pytest.skip("tar executable not available")
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("ok", encoding="utf-8")
    archive = tmp_path / "artifacts.tar.gz"
    subprocess.run(
        [tar_exe, "-C", str(src), "-czf", str(archive), "."],
        # WSL tar has no macOS AppleDouble sidecars. Keep the real dot entry
        # and the small extraction limit independent of host extended attributes.
        env={**os.environ, "COPYFILE_DISABLE": "1"},
        check=True, capture_output=True)
    wsl_direct.safe_extract_tar(
        archive.read_bytes(), tmp_path / "out", max_bytes=100)
    assert (tmp_path / "out" / "a.txt").read_text(encoding="utf-8") == "ok"


def test_safe_extract_tar_rejects_root_file(tmp_path):
    with pytest.raises(ValueError):
        wsl_direct.safe_extract_tar(
            _tar([(".", b"x")]), tmp_path / "out", max_bytes=100)


@pytest.mark.parametrize("entries", [
    [("../escape", b"x")],
    [("/etc/passwd", b"x")],
    [("link", b"/etc/passwd", "symlink")],
])
def test_safe_extract_tar_rejects_unsafe_members(tmp_path, entries):
    with pytest.raises(ValueError):
        wsl_direct.safe_extract_tar(
            _tar(entries), tmp_path / "out", max_bytes=100)


def test_safe_extract_tar_rejects_oversize(tmp_path):
    with pytest.raises(ValueError):
        wsl_direct.safe_extract_tar(
            _tar([("big", b"12345")]), tmp_path / "out", max_bytes=2)


def test_path_to_wsl(monkeypatch):
    class Result:
        returncode = 0
        stdout = b"/mnt/d/work\n"
        stderr = b""

    monkeypatch.setattr(wsl_direct, "_is_windows", lambda: True)
    monkeypatch.setattr(wsl_direct, "distro", lambda: "Ubuntu")
    monkeypatch.setattr(wsl_direct, "_run_wsl", lambda *a, **k: Result())
    assert wsl_direct.path_to_wsl("D:\\work") == "/mnt/d/work"


def test_distro_uses_wsl_default_marker(monkeypatch):
    class Result:
        returncode = 0
        stdout = "* Kali-linux Running 2\nUbuntu Running 2\n"
        stderr = ""

    monkeypatch.setattr(wsl_direct, "_is_windows", lambda: True)
    monkeypatch.setattr(wsl_direct, "_wsl_raw", lambda *a, **k: Result())
    monkeypatch.setattr(wsl_direct.config, "SANDBOX_WSL_DISTRO", "")
    assert wsl_direct.distro() == "Kali-linux"


def test_available_non_windows(monkeypatch):
    wsl_direct.reset_for_tests()
    monkeypatch.setattr(wsl_direct, "_is_windows", lambda: False)
    ok, detail = wsl_direct.available(refresh=True)
    assert ok is False
    assert "Windows" in detail


def test_available_probes_direct_tools(monkeypatch):
    wsl_direct.reset_for_tests()

    class Result:
        returncode = 0
        stdout = b"5.15.0-microsoft-standard-WSL2\n"
        stderr = b""

    calls: list[list[str]] = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return Result()

    monkeypatch.setattr(wsl_direct, "_is_windows", lambda: True)
    monkeypatch.setattr(wsl_direct, "distro", lambda: "Kali")
    monkeypatch.setattr(wsl_direct, "_run_wsl", fake_run)
    ok, detail = wsl_direct.available(refresh=True)
    assert ok is True
    assert "wsl_direct" in detail
    probe = "\n".join(" ".join(call) for call in calls)
    assert "unshare" in probe
    assert "setpriv" in probe
    assert "prlimit" in probe
    assert "wslpath" in probe
    assert "test" in probe
    assert "--unshare-net" not in probe


def test_provision_is_compatible_noop(monkeypatch):
    monkeypatch.setattr(wsl_direct, "_is_windows", lambda: True)
    monkeypatch.setattr(wsl_direct, "distro", lambda: "Kali")
    out = wsl_direct.provision()
    assert out["ok"] is True
    assert out["noop"] is True
    assert out["distro"] == "Kali"


def test_provision_non_windows(monkeypatch):
    monkeypatch.setattr(wsl_direct, "_is_windows", lambda: False)
    with pytest.raises(RuntimeError):
        wsl_direct.provision()


def test_select_runner_windows_uses_wsl_direct_without_docker(monkeypatch):
    monkeypatch.setattr(strict.platform, "system", lambda: "Windows")
    monkeypatch.setattr(wsl_direct, "available", lambda: (False, "missing tools"))
    runner, ok, detail = strict.select_runner()
    assert runner.name == "wsl_direct"
    assert ok is False
    assert detail == "missing tools"


def test_select_runner_darwin_uses_docker(monkeypatch):
    monkeypatch.setattr(strict.platform, "system", lambda: "Darwin")
    runner, _ok, _detail = strict.select_runner()
    assert runner.name == "docker"


def test_kill_terminates_verified_process_group_and_cleans_root(monkeypatch):
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[0] == "cat":
            return type("R", (), {"returncode": 0, "stdout": b"123\n",
                                  "stderr": b""})()
        return Result()

    monkeypatch.setattr(wsl_direct, "distro", lambda: "Kali")
    monkeypatch.setattr(wsl_direct, "_run_wsl", fake_run)
    wsl_direct.WSLDirectRunner().kill("job-1")
    command = "\n".join(" ".join(call) for call in calls)
    assert "grep -qaF" in command
    assert "kill -TERM -- -123" in command
    assert "kill -KILL -- -123" in command
    assert "rm -rf /var/lib/anvil/jobs/anvil-poc-job-1" in command


def test_kill_keeps_root_when_cmdline_does_not_match(monkeypatch):
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[0] == "cat":
            return type("R", (), {"returncode": 0, "stdout": b"123\n",
                                  "stderr": b""})()
        if args[0] == "bash" and "grep -qaF" in args[2]:
            return type("R", (), {"returncode": 1, "stdout": b"",
                                  "stderr": b""})()
        return Result()

    monkeypatch.setattr(wsl_direct, "distro", lambda: "Kali")
    monkeypatch.setattr(wsl_direct, "_run_wsl", fake_run)
    wsl_direct.WSLDirectRunner().kill("job-1")
    command = "\n".join(" ".join(call) for call in calls)
    assert "kill -TERM" not in command
    assert "rm -rf" not in command


def test_reconcile_orphans_only_cleans_anvil_poc_dirs(monkeypatch):
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[0] == "bash" and "ls -1" in args[2]:
            return type("R", (), {"returncode": 0,
                                  "stdout": b"anvil-poc-a\nother\n",
                                  "stderr": b""})()
        return Result()

    monkeypatch.setattr(wsl_direct, "distro", lambda: "Kali")
    monkeypatch.setattr(wsl_direct, "_run_wsl", fake_run)
    wsl_direct.WSLDirectRunner().reconcile_orphans()
    command = "\n".join(" ".join(call) for call in calls)
    assert "rm -rf /var/lib/anvil/jobs/anvil-poc-a" in command
    assert "rm -rf /var/lib/anvil/jobs/other" not in command


def test_reconcile_orphans_respects_active_jobs(monkeypatch):
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[0] == "bash" and "ls -1" in args[2]:
            return type("R", (), {"returncode": 0,
                                  "stdout": b"anvil-poc-job-1\n",
                                  "stderr": b""})()
        return Result()

    monkeypatch.setattr(wsl_direct, "distro", lambda: "Kali")
    monkeypatch.setattr(wsl_direct, "_run_wsl", fake_run)
    wsl_direct.WSLDirectRunner().reconcile_orphans({"job-1"})
    command = "\n".join(" ".join(call) for call in calls)
    assert "rm -rf" not in command
