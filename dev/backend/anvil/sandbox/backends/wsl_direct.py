"""Windows 严格档：直接在现有 WSL2 发行版运行 PoC（v1.68.6）。

不要求 bubblewrap、专用用户或 root provisioning。每次作业在独立 mount/pid
namespace 中运行；`/mnt` 被空 tmpfs 覆盖，源/job 只读 bind，scratch/out 落
ext4，PoC 以 nobody 运行。动态验证需要访问对端设备，因此不做网络隔离。
"""
from __future__ import annotations

import io
import platform
import re
import shlex
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

from ... import config
from ..jobs import JobPaths, RunnerResult, container_name

WSL_ROOT = "/var/lib/anvil"
NOBODY_UID = 65534
NOBODY_GID = 65534
MIB = 1024 * 1024
_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_state = {"at": 0.0, "ok": False, "detail": "not checked", "distro": None}


def _is_windows() -> bool:
    return platform.system() == "Windows"


def _wsl_exe() -> str:
    return shutil.which("wsl.exe") or "wsl.exe"


def _decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data.replace("\x00", "")
    if not data:
        return ""
    if b"\x00" in data[:200]:
        try:
            return data.decode("utf-16-le").replace("\x00", "")
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace").replace("\x00", "")


def _wsl_raw(args: list[str], *, timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(
        [_wsl_exe(), *args], capture_output=True, timeout=timeout)


def _wsl_cmd(args: list[str], *, user: str | None = None,
             distro: str | None = None) -> list[str]:
    cmd = [_wsl_exe()]
    if distro:
        cmd += ["-d", distro]
    if user:
        cmd += ["-u", user]
    # WSL 的 ``--`` 只停止选项解析，仍会经默认 shell 展开参数；只有
    # ``--exec`` 以 CreateProcess 直接执行 argv。所有 WSL 入口共用此处。
    cmd += ["--exec", *args]
    return cmd


def _run_wsl(args: list[str], *, user: str | None = None,
             distro: str | None = None,
             timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        _wsl_cmd(args, user=user, distro=distro),
        capture_output=True, timeout=timeout)


def _default_distro() -> str | None:
    if not _is_windows():
        return None
    try:
        r = _wsl_raw(["-l", "-v"])
    except Exception:  # noqa: BLE001
        return None
    if r.returncode != 0:
        return None
    for line in _decode(r.stdout).splitlines():
        text = line.strip()
        if not text.startswith("*"):
            continue
        parts = text[1:].strip().split()
        if parts:
            return parts[0]
    return None


def distro() -> str | None:
    if config.SANDBOX_WSL_DISTRO:
        return config.SANDBOX_WSL_DISTRO
    return _default_distro()


def available(refresh: bool = False) -> tuple[bool, str]:
    now = time.time()
    if not refresh and now - _state["at"] < 60:
        return bool(_state["ok"]), str(_state["detail"])
    if not _is_windows():
        _state.update(at=now, ok=False, detail="WSL is only available on Windows")
        return False, _state["detail"]
    d = distro()
    if not d:
        _state.update(at=now, ok=False, detail="no WSL distro found")
        return False, _state["detail"]
    probe = (
        "set -e; export PATH=" + _PATH + "; "
        "for c in unshare setpriv prlimit mount setsid ps tar cp bash timeout "
        "env cat mkdir chmod chown grep ls rm wslpath test; do "
        "command -v \"$c\" >/dev/null; done; "
        f"id -u {NOBODY_UID} >/dev/null; "
        f"setpriv --reuid={NOBODY_UID} --regid={NOBODY_GID} --clear-groups "
        "--bounding-set=-all --inh-caps=-all --ambient-caps=-all -- true; "
        "setsid --wait true; "
        "unshare --mount --pid --fork --mount-proc --kill-child "
        "--propagation private -- true"
    )
    try:
        kernel = _decode(_run_wsl(["uname", "-r"], distro=d).stdout).strip()
        if "wsl2" not in kernel.lower() and "microsoft-standard" not in kernel.lower():
            _state.update(at=now, ok=False,
                          detail=f"WSL2 required (kernel={kernel[:80]})")
            return False, _state["detail"]
        r = _run_wsl(["bash", "-c", probe], user="root", distro=d, timeout=30)
        if r.returncode != 0:
            detail = _decode(r.stderr).strip()[:300]
            _state.update(at=now, ok=False,
                          detail=f"WSL direct probe failed: {detail or 'missing tools'}")
            return False, _state["detail"]
    except Exception as exc:  # noqa: BLE001
        _state.update(at=now, ok=False, detail=f"WSL probe failed: {exc}")
        return False, _state["detail"]
    _state.update(at=now, ok=True, detail=f"{d} ready (wsl_direct)", distro=d)
    return True, _state["detail"]


def reset_for_tests() -> None:
    _state.update(at=0.0, ok=False, detail="not checked", distro=None)


def provision() -> dict:
    """兼容旧 CLI/API：WSL2 直跑不需要 root provisioning。"""
    if not _is_windows():
        raise RuntimeError("WSL provisioning is only available on Windows")
    d = distro()
    if not d:
        raise RuntimeError("no WSL distro found")
    return {"ok": True, "distro": d, "returncode": 0, "noop": True,
            "log": "wsl_direct needs no provisioning"}


def path_to_wsl(host_path: str | Path) -> str:
    d = distro()
    if not d:
        raise RuntimeError("no WSL distro found")
    r = _run_wsl(["wslpath", "-a", "-u", str(host_path)], distro=d)
    out = _decode(r.stdout).strip().splitlines()
    if r.returncode != 0 or not out or not out[0].startswith("/"):
        raise RuntimeError(
            f"path translation failed for {host_path}: {_decode(r.stderr)[:200]}")
    return out[0]


def _signal_name(code: int | None) -> str | None:
    if code is None or code <= 128:
        return None
    try:
        import signal as signal_mod
        return signal_mod.Signals(code - 128).name
    except Exception:  # noqa: BLE001
        return f"SIG{code - 128}"


def build_direct_script(*, spec: dict, src: str, job: str,
                        job_root: str) -> str:
    """生成 root 侧启动脚本；真正的 mount/setpriv 在 namespace 内执行。"""
    resources = spec["resources"]
    timeout_s = int(resources["timeout_seconds"])
    inner = f"""set -euo pipefail
mount --bind "$SRC" /src
mount -o remount,bind,ro /src
mount --bind "$JOB" /job
mount -o remount,bind,ro /job
mount --bind "$JOB_ROOT/scratch" /scratch
mount --bind "$JOB_ROOT/out" /out
mount -t tmpfs -o size=16m tmpfs /mnt
exec setpriv --reuid={NOBODY_UID} --regid={NOBODY_GID} --clear-groups \
  --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
  /usr/bin/env -i HOME=/scratch/home TMPDIR=/scratch/home/tmp \
  ANVIL_SKIP_FULL_COPY=1 PATH={_PATH} LANG=C.UTF-8 /bin/bash /job/job.sh
"""
    return f"""set -euo pipefail
export PATH={_PATH}
JOB_ROOT={shlex.quote(job_root)}
SRC={shlex.quote(src)}
JOB={shlex.quote(job)}
mkdir -p /src /job /scratch /out
rm -rf "$JOB_ROOT/scratch" "$JOB_ROOT/out"
mkdir -p "$JOB_ROOT/scratch/home/tmp" "$JOB_ROOT/out"
cat > "$JOB_ROOT/entry.sh" <<'ENTRY'
{inner}ENTRY
chmod 700 "$JOB_ROOT/entry.sh"
chown -R {NOBODY_UID}:{NOBODY_GID} "$JOB_ROOT"
export SRC JOB JOB_ROOT
exec prlimit --as={int(resources['rss_mib']) * MIB} \
  --nproc={int(resources['pids'])} --nofile=1024 \
  --cpu={timeout_s + 60} \
  timeout --signal=TERM --kill-after=5s {timeout_s + 60}s \
  setsid --wait bash -c 'echo $$ > "$JOB_ROOT/pid"; exec unshare \
  --mount --pid --fork --kill-child --mount-proc --propagation private \
  /bin/bash "$JOB_ROOT/entry.sh"'
"""


def safe_extract_tar(data: bytes, dest: Path, *, max_bytes: int) -> None:
    """只解普通文件/目录；拒绝穿越、绝对路径、链接、设备与超限归档。"""
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            name = member.name.replace("\\", "/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if (name.startswith("/") or re.match(r"^[A-Za-z]:", name)
                    or any(p == ".." for p in parts)
                    or member.issym() or member.islnk()
                    or member.isdev() or member.isfifo()):
                raise ValueError(f"unsafe tar member: {member.name!r}")
            if not parts:
                # ``tar -C out -czf - .`` 的首个成员是根目录条目（``.`` /
                # ``./``）；只放行目录，其余空路径继续拒绝。
                if member.isdir():
                    continue
                raise ValueError(f"unsafe tar member: {member.name!r}")
            target = dest.joinpath(*parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            total += int(member.size)
            if total > max_bytes:
                raise ValueError("artifact archive exceeds limit")
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(member)
            if src is None:
                raise ValueError(f"cannot read tar member {member.name!r}")
            with open(target, "wb") as fh:
                shutil.copyfileobj(src, fh)


class WSLDirectRunner:
    name = "wsl_direct"

    def available(self) -> tuple[bool, str]:
        return available()

    def provision(self) -> dict:
        return provision()

    def _job_root(self, job_id: str) -> str:
        return f"{WSL_ROOT}/jobs/{container_name(job_id)}"

    def _cleanup_root(self, root: str, *, d: str) -> bool:
        """终止 pid 对应的进程组并删除作业根；无法验证时保留现场。"""
        try:
            pid = _decode(_run_wsl(
                ["cat", f"{root}/pid"], user="root", distro=d,
                timeout=10).stdout).strip()
            if pid.isdigit():
                alive = _run_wsl(
                    ["test", "-d", f"/proc/{pid}"],
                    user="root", distro=d, timeout=10)
                if alive.returncode == 0:
                    check = _run_wsl(
                        ["bash", "-c",
                         f"grep -qaF {shlex.quote(root)} /proc/{pid}/cmdline"],
                        user="root", distro=d, timeout=10)
                    if check.returncode != 0:
                        return False
                    _run_wsl(["bash", "-c", f"kill -TERM -- -{pid}"],
                             user="root", distro=d, timeout=10)
                    time.sleep(1)
                    _run_wsl(["bash", "-c", f"kill -KILL -- -{pid}"],
                             user="root", distro=d, timeout=10)
        except Exception:  # noqa: BLE001
            pass
        try:
            _run_wsl(["rm", "-rf", root], user="root", distro=d, timeout=30)
        except Exception:  # noqa: BLE001
            pass
        return True

    def kill(self, job_id: str | None) -> None:
        d = distro()
        if not d or not job_id:
            return
        self._cleanup_root(self._job_root(job_id), d=d)

    def reconcile_orphans(self, active_job_ids: set[str] | None = None) -> None:
        """清理启动前遗留的 anvil-poc-* 作业目录与进程。"""
        d = distro()
        if not d:
            return
        active = {container_name(job_id) for job_id in (active_job_ids or set())}
        try:
            r = _run_wsl(
                ["bash", "-c", f"ls -1 {shlex.quote(WSL_ROOT + '/jobs')} 2>/dev/null || true"],
                user="root", distro=d, timeout=30)
        except Exception:  # noqa: BLE001
            return
        for name in _decode(r.stdout).splitlines():
            name = name.strip()
            if not name.startswith("anvil-poc-") or name in active:
                continue
            self._cleanup_root(f"{WSL_ROOT}/jobs/{name}", d=d)

    def run(self, *, spec: dict, paths: JobPaths, job_id: str,
            log_path: Path) -> RunnerResult:
        ok, detail = available()
        if not ok:
            raise RuntimeError(detail)
        if spec.get("image"):
            raise RuntimeError("wsl_direct does not support Docker images")
        d = distro()
        assert d
        job_root = self._job_root(job_id)
        try:
            _run_wsl(["mkdir", "-p", f"{job_root}", "/src", "/job", "/scratch", "/out"],
                     user="root", distro=d)
            src = path_to_wsl(paths.source)
            job = path_to_wsl(paths.script.parent)
            script = build_direct_script(
                spec=spec, src=src, job=job, job_root=job_root)
            cmd = _wsl_cmd(["bash", "-c", script], user="root", distro=d)
            with open(log_path, "ab") as log:
                log.write(("[anvil] " + " ".join(cmd) + "\n").encode())
                log.flush()
                proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
                timed_out = False
                try:
                    code = proc.wait(
                        timeout=int(spec["resources"]["timeout_seconds"]) + 120)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    self.kill(job_id)
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    code = proc.poll()
                log.write(f"\n[anvil] wsl exit={code} timed_out={timed_out}\n".encode())

            paths.artifacts.mkdir(parents=True, exist_ok=True)
            for child in paths.artifacts.iterdir():
                if child.is_file() or child.is_symlink():
                    child.unlink(missing_ok=True)
                elif child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
            export_error: str | None = None
            arch = _run_wsl(
                ["tar", "-C", f"{job_root}/out", "-czf", "-", "."],
                user="root", distro=d, timeout=120)
            if arch.returncode == 0 and arch.stdout:
                try:
                    safe_extract_tar(
                        arch.stdout, paths.artifacts,
                        max_bytes=int(spec["resources"]["artifact_mib"]) * MIB)
                except ValueError as exc:
                    export_error = str(exc)
            else:
                export_error = _decode(arch.stderr)[:2000] or "tar export failed"
            if export_error:
                (paths.logs / "export-error.txt").write_text(
                    export_error, encoding="utf-8")
            return RunnerResult(
                exit_code=code,
                timed_out=timed_out or code == 124,
                signal=_signal_name(code), backend=self.name,
                export_error=export_error)
        finally:
            try:
                _run_wsl(["rm", "-rf", job_root],
                         user="root", distro=d, timeout=30)
            except Exception:  # noqa: BLE001
                pass
