"""沙箱实例的单写者（M0）。

只负责生命周期记录与后端选择；策略、作业、审批在后续里程碑扩展。
DB 表缺失时不阻塞执行（记不到实例而已），避免一个观测表把角色跑挂。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import config, run_status
from ..db import open_conn
from ..util import jloads, now_iso, parse_utc
from ..sandbox import canary as sandbox_canary
from ..sandbox import capabilities as sandbox_capabilities
from ..sandbox import env as sandbox_env
from ..sandbox import job_status
from ..sandbox import jobs as sandbox_jobs
from ..sandbox import monitor as sandbox_monitor
from ..sandbox.backends import make_backend
from ..sandbox.backends import docker as docker_backend
from ..sandbox.backends import strict as strict_backend
from ..sandbox.errors import QuotaExceeded, SandboxUnavailable

logger = logging.getLogger("anvil.sandbox")
_backend: Any = None


def get_backend() -> Any:
    global _backend
    if _backend is None:
        _backend = make_backend()
    return _backend


def backend_name() -> str:
    return str(getattr(get_backend(), "name", "host"))


def reset_for_tests(backend: Any = None) -> None:
    """测试注入 FakeBackend；生产不使用。"""
    global _backend
    _backend = backend
    try:
        from ..sandbox import canary as sandbox_canary
        sandbox_canary.clear_version_probe_cache()
    except Exception:  # noqa: BLE001 —— 测试清理不阻断
        pass


def new_instance_id() -> str:
    return "sbi_" + uuid.uuid4().hex


def create_instance(
    conn,
    *,
    role_slug: str | None,
    scope_kind: str,
    scope_id: str,
    backend: str,
    tier: str = "standard",
    profile: str = "standard",
    capabilities: dict | None = None,
    root_dir: str | None = None,
    rss_limit_mib: int | None = None,
    pids_limit: int | None = None,
    disk_limit_mib: int | None = None,
    workspace_path: str | None = None,
    instance_id: str | None = None,
) -> str:
    """插入一条 starting 实例；返回 id，表缺失时返回空串。"""
    iid = instance_id or new_instance_id()
    now = now_iso()
    generation = 1
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(generation), 0) + 1 AS g FROM sandbox_instances "
            "WHERE scope_kind=? AND scope_id=?", (scope_kind, scope_id)).fetchone()
        if row is not None:
            generation = int(row["g"] or 1)
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute(
            "INSERT INTO sandbox_instances "
            "(id, scope_kind, scope_id, role_slug, backend, tier, profile, "
            " capabilities_json, status, generation, root_dir, rss_limit_mib, "
            " pids_limit, disk_limit_mib, workspace_path, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, scope_kind, scope_id, role_slug, backend, tier, profile,
             json.dumps(capabilities or {}, ensure_ascii=False), "starting",
             generation, root_dir, rss_limit_mib, pids_limit, disk_limit_mib,
             workspace_path, now, now),
        )
        try:
            from . import ledger
            ledger.emit_audit(
                conn, role_slug=role_slug, task_id=None,
                action="sandbox.instance.spawned",
                payload={"instance_id": iid, "backend": backend, "tier": tier,
                         "profile": profile, "scope_kind": scope_kind,
                         "scope_id": scope_id})
        except Exception:  # noqa: BLE001 —— 审计失败不阻断执行
            pass
        conn.commit()
    except sqlite3.OperationalError:
        return ""
    return iid


def bind_instance(conn, instance_id: str, *, pid: int | None,
                  native_handle: str | None, root_dir: str | None = None) -> None:
    if not instance_id:
        return
    try:
        conn.execute(
            "UPDATE sandbox_instances SET pid=?, native_handle=?, status='running', "
            "root_dir=COALESCE(?, root_dir), updated_at=? WHERE id=?",
            (pid, native_handle, root_dir, now_iso(), instance_id))
        conn.commit()
    except sqlite3.OperationalError:
        pass


def finish_instance(conn, instance_id: str, *, exit_reason: str | None = None) -> None:
    if not instance_id:
        return
    now = now_iso()
    try:
        row = conn.execute(
            "SELECT role_slug, backend, profile FROM sandbox_instances WHERE id=?",
            (instance_id,)).fetchone()
        cur = conn.execute(
            "UPDATE sandbox_instances SET status='exited', exit_reason=?, "
            "ended_at=?, updated_at=? WHERE id=? AND status IN "
            "('starting','running','stopping')",
            (exit_reason, now, now, instance_id))
        if cur.rowcount and row is not None:
            try:
                from . import ledger
                ledger.emit_audit(
                    conn, role_slug=row["role_slug"], task_id=None,
                    action="sandbox.instance.exited",
                    payload={"instance_id": instance_id,
                             "backend": row["backend"], "profile": row["profile"],
                             "exit_reason": exit_reason})
            except Exception:  # noqa: BLE001
                pass
        conn.commit()
    except sqlite3.OperationalError:
        pass


def finish_instance_standalone(instance_id: str, *, exit_reason: str | None = None) -> None:
    if not instance_id:
        return
    try:
        conn = open_conn(config.SQLITE_PATH)
    except Exception:  # noqa: BLE001 —— 观测失败不影响执行
        return
    try:
        finish_instance(conn, instance_id, exit_reason=exit_reason)
    finally:
        conn.close()


def record_oneshot(*, native_session_id: str | None, pid: int | None,
                   backend: str | None = None) -> str:
    """one-shot 进程的实例记录；任一失败都返回空串，不阻断 spawn。"""
    if not native_session_id:
        return ""
    try:
        conn = open_conn(config.SQLITE_PATH)
    except Exception:  # noqa: BLE001
        return ""
    try:
        iid = create_instance(
            conn,
            role_slug=None,
            scope_kind="one_shot",
            scope_id=native_session_id,
            backend=backend or backend_name(),
            capabilities=_safe_capabilities(),
        )
        bind_instance(conn, iid, pid=pid, native_handle=native_session_id)
        return iid
    finally:
        conn.close()


def reconcile_startup(conn) -> None:
    """启动自愈：上一进程留下的活跃实例一律标 stale。"""
    now = now_iso()
    try:
        conn.execute(
            "UPDATE sandbox_instances SET status='stale', ended_at=?, updated_at=? "
            "WHERE status IN ('starting','running','stopping')", (now, now))
        conn.commit()
    except sqlite3.OperationalError:
        pass


def terminate_process(proc, *, graceful: bool = True) -> None:
    get_backend().kill(proc, graceful=graceful)


def spawn_stdio(conn, *, executable: str, args: list[str], cwd: str,
                env: dict[str, str], role_slug: str | None = None,
                scope_id: str | None = None, policy=None,
                preserve_host_npm_cache: bool = False):
    """按标准档启动一个 stdio 子进程（MCP 探针）；返回 SandboxProcess。"""
    from ..sandbox import env as sandbox_env
    from ..sandbox import instances as sandbox_instances
    from ..sandbox.ports import SpawnRequest

    backend = get_backend()
    iid = new_instance_id()
    root_dir = ""
    if config.SANDBOX_ENABLED and config.SANDBOX_MODE != "host-unsafe":
        try:
            root_dir = str(sandbox_instances.prepare(role_slug or "probes", iid))
            home, tmp = sandbox_env.prepare_home(cwd, cwd, root_dir)
            env = sandbox_env.apply_standard_env(
                env, home=home, tmp=tmp,
                preserve_host_npm_cache=preserve_host_npm_cache)
        except Exception:  # noqa: BLE001 —— 环境重定向失败不阻断探针
            pass
    try:
        caps = backend.capabilities().as_dict()
    except Exception:  # noqa: BLE001
        caps = {}
    instance_id = create_instance(
        conn, role_slug=role_slug, scope_kind="mcp_probe",
        scope_id=scope_id or executable, backend=getattr(backend, "name", "host"),
        capabilities=caps, root_dir=root_dir or None,
        rss_limit_mib=512, pids_limit=64, workspace_path=cwd, instance_id=iid)
    req = SpawnRequest(
        executable=executable, args=args, cwd=cwd, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        instance_id=instance_id or None, instance_dir=root_dir or None,
        workspace_path=cwd, role_slug=role_slug, policy=policy)
    try:
        sp = backend.spawn_stdio(req)
    except Exception:
        if instance_id:
            try:
                finish_instance(conn, instance_id, exit_reason="spawn_error")
            except Exception:  # noqa: BLE001
                pass
        raise
    if instance_id:
        try:
            bind_instance(conn, instance_id, pid=sp.popen.pid,
                          native_handle=sp.native_handle,
                          root_dir=root_dir or None)
        except Exception:  # noqa: BLE001
            pass
    return sp


def _safe_capabilities() -> dict:
    try:
        return get_backend().capabilities().as_dict()
    except Exception:  # noqa: BLE001
        return {}


def get_backend_by_name(name: str | None) -> Any:
    current = get_backend()
    if not name or name == getattr(current, "name", None):
        return current
    if name == "host":
        from ..sandbox.backends.host import HostBackend

        return HostBackend()
    return current


# ---- 运行时金丝雀 / 能力矩阵 ----------------------------------------------

def runtime_id_for_role(conn, role_slug: str | None) -> tuple[str, dict]:
    """角色的运行时 id 与冻结/实时策略。

    角色不存在时回退默认运行时；这样 API 直接 ``POST /runs`` 也会经过同一道门。
    """
    effective: dict = {}
    if conn is not None and role_slug:
        try:
            from . import roles as roles_service
            effective = roles_service.effective_config(conn, role_slug) or {}
        except Exception:  # noqa: BLE001 —— 配置读取失败不应掩盖运行时门禁
            effective = {}
    projection = effective.get("projection") or {}
    rt = projection.get("runtime") if isinstance(projection, dict) else None
    runtime_id = rt.get("id") if isinstance(rt, dict) else rt
    return str(runtime_id or config.DEFAULT_RUNTIME), effective


def runtime_policy(conn, role_slug: str | None, task: dict | None = None):
    from ..sandbox import policy as sandbox_policy
    _runtime_id, effective = runtime_id_for_role(conn, role_slug)
    return sandbox_policy.resolve_for_run(effective, task)


def runtime_dispatch_guard(conn, *, role_slug: str | None = None,
                           runtime_id: str | None = None,
                           task: dict | None = None,
                           policy=None) -> tuple[bool, str]:
    """派发前检查：该 runtime+policy+OS+backend 组合是否可用。

    - host-unsafe / sandbox disabled：开发/测试旁路，不跑金丝雀（绝不能作为修复手段）。
    - 其余情况读缓存；缺缓存或键变化时真实跑一次金丝雀。
    - 失败返回可直接展示给 human 的原因，调用方应拒绝本次派发。
    """
    if not config.SANDBOX_ENABLED or config.SANDBOX_MODE == "host-unsafe":
        return True, ""
    if runtime_id is None:
        runtime_id, _effective = runtime_id_for_role(conn, role_slug)
    policy_obj = policy or runtime_policy(conn, role_slug, task)
    try:
        result = sandbox_canary.run_canary(
            conn, runtime_id, policy=policy_obj, backend=get_backend())
    except Exception as exc:  # noqa: BLE001 —— 检查本身失败也要拒绝派发
        return False, (
            f"运行时 {runtime_id} 环境检查失败：{exc}。"
            "请 human 在宿主终端运行 `anvil sandbox self-check --force` 刷新能力矩阵（角色执行会 403）。")
    if result.get("ok"):
        return True, ""
    detail = str(result.get("detail") or "金丝雀失败").strip()
    return False, (
        f"运行时 {runtime_id} 在当前环境（{result.get('key_parts', {}).get('os', '-')}"
        f" / {result.get('key_parts', {}).get('sandbox_backend', '-')}）不可用：{detail}。"
        "本次不会派发/启动 run。请 human 在宿主终端运行 "
        "`anvil sandbox self-check --force` 刷新能力矩阵（角色执行会 403）；"
        "environment 类失败可在修复后自动恢复。")


def capability_matrix(conn=None) -> dict:
    """运行时 × 沙箱后端/OS 的实际可用性（缓存视图，不触发模型调用）。"""
    backend = get_backend()
    policy_obj = runtime_policy(conn, None)
    parts = sandbox_canary.key_parts(
        "*", "*", policy_obj.policy_digest, getattr(backend, "name", "host"))
    runtimes: list[dict] = []
    try:
        from . import runtime as runtime_service
        records = runtime_service.list_all(conn) if conn is not None else []
        if not records:
            records = [
                {"id": rid, "display_name": d.get("display_name") or rid,
                 "executable_path": d.get("executable"), "detected_version": None,
                 "status": None}
                for rid, d in runtime_service.load_definitions().items()
            ]
        for rt in records:
            rid = str(rt.get("id") or "")
            if not rt.get("executable_path"):
                info = sandbox_canary.runtime_info(conn, rid)
                rt = {**rt, "executable_path": info.get("executable")}
            canary = sandbox_canary.load_latest(conn, rid)
            key_matches = bool(
                canary
                and canary.get("policy_digest") == policy_obj.policy_digest
                and canary.get("sandbox_backend") == getattr(backend, "name", "host")
                and canary.get("os") == sandbox_canary.os_tag()
                # 升级后旧环境契约版本的证据不算匹配（#144）。
                and canary.get("env_contract") == parts["env_contract"])
            runtimes.append({
                "runtime_id": rid,
                "display_name": rt.get("display_name") or rid,
                "executable_path": rt.get("executable_path"),
                "detected_version": rt.get("detected_version"),
                "status": rt.get("status"),
                "canary": canary,
                "key_matches": key_matches,
                "available": bool(canary and canary.get("ok") and key_matches),
            })
    except Exception as exc:  # noqa: BLE001 —— 状态接口不能因探测失败而 500
        return {"os": sandbox_canary.os_tag(), "sandbox_backend": getattr(backend, "name", "host"),
                "policy_digest": policy_obj.policy_digest, "runtimes": [],
                "error": str(exc)}
    unavailable = [
        r["runtime_id"] for r in runtimes
        if r.get("canary") and not r.get("canary", {}).get("ok")
        and r.get("key_matches")]
    unchecked = [
        r["runtime_id"] for r in runtimes
        if not r.get("canary") or not r.get("key_matches")
    ]
    return {
        "os": sandbox_canary.os_tag(),
        "sandbox_backend": getattr(backend, "name", "host"),
        "policy_digest": policy_obj.policy_digest,
        "runtimes": runtimes,
        "unavailable": unavailable,
        "unchecked": unchecked,
        "key_template": parts,
    }


# ---- 状态 / 自检 -----------------------------------------------------------

def status(conn=None) -> dict:
    backend = get_backend()
    try:
        caps = backend.capabilities().as_dict()
    except Exception:  # noqa: BLE001
        caps = {}
    substrates = sandbox_capabilities.substrates()
    warnings: list[str] = []
    if not config.SANDBOX_ENABLED:
        warnings.append("sandbox_disabled")
    if config.SANDBOX_MODE == "host-unsafe":
        warnings.append("host_unsafe")
    if config.SANDBOX_MODE == "enforce" and backend.name == "host":
        warnings.append("standard_degraded")
    strict_runner, strict_ok, strict_detail = strict_backend.select_runner()
    if not strict_ok:
        warnings.append("strict_unavailable")
    matrix = capability_matrix(conn)
    for rid in matrix.get("unavailable") or []:
        warnings.append(f"runtime_unavailable:{rid}")
    counts: dict = {}
    if conn is not None:
        try:
            for state in ("starting", "running", "exited", "stale", "killed"):
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM sandbox_instances WHERE status=?",
                    (state,)).fetchone()
                counts[state] = int(row["n"] or 0) if row else 0
        except sqlite3.OperationalError:
            pass
    return {
        "mode": config.SANDBOX_MODE,
        "enabled": bool(config.SANDBOX_ENABLED),
        "standard": {
            "available": True,
            "backend": backend.name,
            "capabilities": caps,
        },
        "strict": {
            "available": bool(strict_ok),
            "backend": strict_runner.name if strict_ok else None,
            "substrate": strict_runner.name,
            "detail": strict_detail,
        },
        "substrates": substrates,
        "warnings": warnings,
        "runtime_capabilities": matrix,
        "counts": counts,
    }


def self_check(conn=None, *, force: bool = False,
               runtime_id: str | None = None) -> dict:
    """轻量自检 + 目标运行时的真实金丝雀。

    金丝雀会消耗少量模型调用；默认读缓存，``force=True`` 或版本/策略/OS/后端
    变化时重跑。没有 conn 时退化为旧行为（只做轻量检查，不落库）。
    """
    backend = get_backend()
    try:
        caps = backend.capabilities().as_dict()
    except Exception:  # noqa: BLE001
        caps = {}
    checks: dict = {"backend": backend.name, "capabilities": caps}
    ok = True
    if backend.name == "seatbelt":
        try:
            from ..sandbox.backends.seatbelt import _preflight
            checks["profile_preflight"] = bool(_preflight("(version 1)(allow default)"))
        except Exception:  # noqa: BLE001
            checks["profile_preflight"] = False
        ok = ok and bool(checks["profile_preflight"])
    if config.SANDBOX_MODE == "host-unsafe":
        ok = False
        checks["host_unsafe"] = True
    # 后端从 agent shell 启动时会把宿主会话变量带进角色；角色环境会清洗，
    # 但仍要显式提示，避免把“从 agent shell 启动”当成正常部署方式。
    markers = sandbox_env.host_session_env(os.environ)
    checks["host_session_env"] = markers
    if conn is not None:
        rid = runtime_id or config.DEFAULT_RUNTIME
        canary = sandbox_canary.run_canary(
            conn, rid, policy=runtime_policy(conn, None), force=force,
            backend=backend)
        checks["runtime_canary"] = canary
        checks["capability_matrix"] = capability_matrix(conn)
        if not canary.get("ok"):
            ok = False
    warnings = list(status(conn).get("warnings") or [])
    if markers:
        warnings.append(
            "backend started from an agent shell; host session env will be "
            "stripped from role processes: " + ", ".join(markers))
    return {"ok": ok, "checks": checks, "warnings": warnings}


def run_view(conn, run: dict) -> dict:
    instance_id = run.get("sandbox_instance_id")
    row = None
    if instance_id:
        try:
            row = conn.execute(
                "SELECT * FROM sandbox_instances WHERE id=?", (instance_id,)).fetchone()
        except sqlite3.OperationalError:
            row = None
    inst = dict(row) if row is not None else None
    return {
        "run_id": run.get("id"),
        "instance_id": instance_id,
        "instance": inst,
        "backend": inst.get("backend") if inst else None,
        "profile": inst.get("profile") if inst else None,
        "network": "host",
        "capabilities": json.loads(inst.get("capabilities_json") or "{}") if inst else {},
        "peak": json.loads(inst.get("peak_json") or "{}") if inst else {},
        "exit_reason": inst.get("exit_reason") if inst else None,
    }


# ---- 严格档作业（M2a） -----------------------------------------------------

def strict_available() -> tuple[bool, str]:
    _runner, ok, detail = strict_backend.select_runner()
    return ok, detail


def provision_strict(conn, *, consent: bool) -> dict:
    """Windows WSL 兼容入口；wsl_direct 不需要 root provisioning。"""
    if not consent:
        raise ValueError("provisioning requires explicit consent")
    runner, _ok, _detail = strict_backend.select_runner()
    if getattr(runner, "name", None) != "wsl_direct":
        raise SandboxUnavailable("provisioning is only required for Windows WSL")
    try:
        result = runner.provision()
    except RuntimeError as exc:
        raise SandboxUnavailable(str(exc)) from exc
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug="human", task_id=None, action="sandbox.provision",
            payload={"ok": result.get("ok"), "distro": result.get("distro"),
                     "returncode": result.get("returncode"),
                     "log_tail": str(result.get("log") or "")[-1000:]})
        conn.commit()
    except Exception:  # noqa: BLE001
        pass
    return result


def _job_dict(row) -> dict | None:
    if row is None:
        return None
    job = dict(row)
    job["spec"] = jloads(job.get("spec_json") or "{}", {})
    job["evidence"] = jloads(job.get("evidence_json") or "{}", {})
    # 检查作业的运行结果直接投影出来；PoC 作业为 None。
    job["check_result"] = (
        job["evidence"].get("check") if job.get("kind") == "check" else None)
    # v1.8x #234 canonical fields. ``tier`` stays readable for the v1.7x
    # compatibility window; ``poc_job_id`` is a typed view of a PoC job.
    job["sandbox_tier"] = (
        job.get("sandbox_tier") or job.get("tier") or "standard")
    job["poc_job_id"] = job["id"] if job.get("kind") == "poc" else None
    return job


def _first_id(*values) -> str | None:
    for value in values:
        if value not in (None, ""):
            return str(value)
    return None


def _job_coordinates(conn, spec_raw: dict) -> dict:
    """Resolve execution coordinates for a job from explicit refs and shadows.

    Raw request fields win; the legacy check refs (``lock_ref``/``green_ref``/
    ``counterfactual``) are read as fallbacks. Cycle/loop identity is resolved
    from the additive ``workflow_slices`` shadow when not supplied. Everything
    is nullable: a Task-level PoC has no cycle/loop coordinates.
    """
    raw = spec_raw if isinstance(spec_raw, dict) else {}
    refs: list[dict] = [raw]
    for key in ("lock_ref", "green_ref", "counterfactual"):
        ref = raw.get(key)
        if isinstance(ref, dict):
            refs.append(ref)

    def first(*keys) -> str | None:
        for ref in refs:
            for key in keys:
                value = _first_id(ref.get(key))
                if value:
                    return value
        return None

    coords = {
        "workflow_id": first("workflow_id"),
        "slice_id": first("slice_id", "scope_step_id", "step_id"),
        "cycle_id": first("cycle_id"),
        "loop_item_id": first("loop_item_id"),
        "run_id": first("run_id"),
        "attempt_id": first("attempt_id"),
    }
    if coords["workflow_id"] and coords["slice_id"]:
        try:
            row = conn.execute(
                "SELECT cycle_id, loop_item_id FROM workflow_slices "
                "WHERE workflow_id=? AND slice_id=?",
                (coords["workflow_id"], coords["slice_id"])).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            coords["cycle_id"] = coords["cycle_id"] or row["cycle_id"]
            coords["loop_item_id"] = (
                coords["loop_item_id"] or row["loop_item_id"])
    return coords


def create_job(conn, *, spec_raw: dict, actor_role: str | None,
               actor_is_human: bool, check_available: bool = True,
               kind: str = "poc", commit: bool = True) -> dict:
    if kind == "check":
        return _create_check_job(
            conn, spec_raw=spec_raw, actor_role=actor_role,
            actor_is_human=actor_is_human, commit=commit)
    if kind != "poc":
        raise ValueError("kind must be poc or check")
    spec = sandbox_jobs.parse_spec(spec_raw)
    if not actor_is_human and not spec.get("task_id") and not spec.get("finding_id"):
        raise PermissionError("agent PoC jobs must be bound to a task or finding")
    task_id = spec.get("task_id")
    if spec.get("finding_id"):
        try:
            row = conn.execute(
                "SELECT id, task_id FROM task_findings WHERE id=?",
                (spec["finding_id"],)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is None:
            raise LookupError("finding not found")
        if task_id and task_id != row["task_id"]:
            raise LookupError("finding does not belong to the task")
        task_id = task_id or row["task_id"]
        spec["task_id"] = task_id
    if task_id:
        row = conn.execute(
            "SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise LookupError("task not found")
    if check_available:
        ok, detail = strict_available()
        if not ok:
            raise SandboxUnavailable(detail)
    _check_quota(conn, task_id=task_id, actor_role=actor_role)
    job_id = "poc_" + uuid.uuid4().hex
    now = now_iso()
    status = "queued"
    approval = "not_required"
    if not actor_is_human and spec["profile"] != "safe":
        status = "waiting_approval"
        approval = "pending"
    coords = _job_coordinates(conn, spec_raw)
    conn.execute(
        "INSERT INTO sandbox_jobs "
        "(id, kind, task_id, finding_id, created_by, created_by_type, tier, "
        " sandbox_tier, profile, spec_json, spec_hash, status, approval_status, "
        " timeout_seconds, workflow_id, slice_id, cycle_id, loop_item_id, run_id, "
        " attempt_id, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (job_id, "poc", task_id, spec.get("finding_id"),
         actor_role or "human", "human" if actor_is_human else "role",
         "strict", "strict", spec["profile"],
         json.dumps(spec, ensure_ascii=False),
         sandbox_jobs.spec_hash(spec), status, approval,
         int(spec["resources"]["timeout_seconds"]),
         coords["workflow_id"], coords["slice_id"], coords["cycle_id"],
         coords["loop_item_id"], coords["run_id"], coords["attempt_id"],
         now, now),
    )
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=actor_role or "human", task_id=spec.get("task_id"),
            action="sandbox.job.created",
            payload={"job_id": job_id, "profile": spec["profile"],
                     "network": spec["network"],
                     "finding_id": spec.get("finding_id")})
    except Exception:  # noqa: BLE001
        pass
    conn.commit()
    return _job_dict(conn.execute(
        "SELECT * FROM sandbox_jobs WHERE id=?", (job_id,)).fetchone())  # type: ignore[return-value]


def _create_check_job(conn, *, spec_raw: dict, actor_role: str | None,
                      actor_is_human: bool, commit: bool = True) -> dict:
    """创建检查作业：绑定任务工作区、不要求 finding、默认标准档 network=none。

    生产检查按 ADR-0005 使用标准档；这里不要求严格档后端可用。
    """
    spec = sandbox_jobs.parse_check_spec(spec_raw)
    task_id = spec["task_id"]
    row = conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise LookupError("task not found")
    _check_quota(conn, task_id=task_id, actor_role=actor_role)
    job_id = "chk_" + uuid.uuid4().hex
    now = now_iso()
    status = "queued"
    approval = "not_required"
    install = (spec.get("check") or {}).get("install") or {}
    # 安装生产依赖需要网络时按 ADR-0003 人工审批。
    if not actor_is_human and (spec["profile"] != "safe"
                               or install.get("network_required")):
        status = "waiting_approval"
        approval = "pending"
    coords = _job_coordinates(conn, spec_raw)
    conn.execute(
        "INSERT INTO sandbox_jobs "
        "(id, kind, task_id, finding_id, created_by, created_by_type, tier, "
        " sandbox_tier, profile, spec_json, spec_hash, status, approval_status, "
        " timeout_seconds, workflow_id, slice_id, cycle_id, loop_item_id, run_id, "
        " attempt_id, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (job_id, "check", task_id, None,
         actor_role or "human", "human" if actor_is_human else "role",
         "standard", "standard", spec["profile"],
         json.dumps(spec, ensure_ascii=False),
         sandbox_jobs.spec_hash(spec), status, approval,
         int(spec["resources"]["timeout_seconds"]),
         coords["workflow_id"], coords["slice_id"], coords["cycle_id"],
         coords["loop_item_id"], coords["run_id"], coords["attempt_id"],
         now, now),
    )
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=actor_role or "human", task_id=task_id,
            action="sandbox.job.created",
            payload={"job_id": job_id, "kind": "check",
                     "profile": spec["profile"], "network": spec["network"],
                     "check_id": (spec.get("check") or {}).get("id")})
    except Exception:  # noqa: BLE001
        pass
    if commit:
        conn.commit()
    return _job_dict(conn.execute(
        "SELECT * FROM sandbox_jobs WHERE id=?", (job_id,)).fetchone())  # type: ignore[return-value]


def _engine_check(item: dict, check_id: str) -> dict:
    """把切片 spec 的引擎验收项转换成检查作业的 check 声明。"""
    check: dict = {"id": check_id, "kind": item["kind"]}
    if item["kind"] == "test":
        check["pytest"] = item["pytest"]
    elif item["kind"] == "command":
        if item.get("cmd") is not None:
            check["cmd"] = item["cmd"]
        else:
            check["argv"] = item["argv"]
        check["exit_code"] = item["exit_code"]
    elif item["kind"] == "file_assert":
        check["path"] = item["path"]
        if item.get("contains") is not None:
            check["contains"] = item["contains"]
    return check


def create_slice_checks(conn, *, task_id: str, step_id: str, slice_key: str,
                        spec: dict, workflow_id: str | None = None,
                        run_id: str | None = None,
                        actor_role: str | None = None,
                        actor_is_human: bool = False,
                        commit: bool = True) -> list[dict]:
    """为切片 spec 中可机械化的验收项创建引擎红跑作业。

    test / command / file_assert 由引擎执行并写入验收证据；manual 项不创建
    作业（判定者与判定方法随 slice spec 持久化，留给 decide 阶段）。
    """
    from .slice_spec import engine_checks

    created: list[dict] = []
    for item in engine_checks(spec):
        raw = {
            "task_id": task_id,
            "reason": f"slice {slice_key} acceptance {item['id']}",
            "check": _engine_check(item, f"{step_id}.{item['id']}"),
        }
        if workflow_id:
            raw["workflow_id"] = workflow_id
            raw["slice_id"] = step_id
            raw["lock_ref"] = {"workflow_id": workflow_id, "step_id": step_id}
        if run_id:
            # Slice submission runs are work runs; attempt_id derives from run_id.
            raw["run_id"] = run_id
            raw["attempt_id"] = run_id
        created.append(create_job(
            conn, spec_raw=raw, actor_role=actor_role,
            actor_is_human=actor_is_human, kind="check", commit=commit))
    return created


def create_slice_green_checks(conn, *, task_id: str, workflow_id: str,
                              slice_key: str, scope_step_id: str,
                              spec: dict, lock: dict,
                              run_id: str | None = None,
                              actor_role: str | None = None,
                              commit: bool = True) -> list[dict]:
    """verify 阶段由引擎重跑锁定检查（绿跑）。

    绿跑前用红跑记录的锁定集合校验基础环境哈希；不一致时跳过该检查，不产生
    绿跑证据（decide 将看到 ``unknown``，不能据此通过）。manual 项不由引擎执行。
    """
    from . import env_integrity
    from .slice_spec import engine_checks

    locked_baselines = {
        str(entry.get("id") or ""): entry.get("test_count_baseline")
        for entry in (lock or {}).get("checks") or []
        if isinstance(entry, dict)
    }
    created: list[dict] = []
    for item in engine_checks(spec):
        check_id = f"{scope_step_id}.{item['id']}"
        check = _engine_check(item, check_id)
        # 绿跑必须对照红跑锁定的测试数基线，而不只是本次运行的 collect 输出。
        locked_baseline = locked_baselines.get(check_id)
        if locked_baseline is not None:
            check["min_collected"] = int(locked_baseline)
        raw = {
            "task_id": task_id,
            "workflow_id": workflow_id,
            "slice_id": scope_step_id,
            "reason": f"slice {slice_key} green run {item['id']}",
            "check": check,
            "green_ref": {
                "workflow_id": workflow_id,
                "slice_key": slice_key,
                "scope_step_id": scope_step_id,
                "check_id": check_id,
            },
        }
        if run_id:
            # Slice submission runs are work runs; attempt_id derives from run_id.
            raw["run_id"] = run_id
            raw["attempt_id"] = run_id
        parsed = sandbox_jobs.parse_check_spec(raw)
        try:
            env_integrity.guard_green_environment(lock, check_id, parsed)
        except env_integrity.EnvironmentMismatch:
            # 基础环境与红跑不一致：不执行绿跑，留待人工处理。
            continue
        created.append(create_job(
            conn, spec_raw=raw, actor_role=actor_role,
            actor_is_human=False, kind="check", commit=commit))
    return created


def evaluate_dependencies(conn, *, task_id: str, workflow_id: str,
                          slice_key: str, actor_role: str | None = None,
                          commit: bool = True) -> dict | None:
    """比较锁定依赖集与当前依赖集，记录 delta；测试闭包变化升级人工。

    依赖可变化但必须记录；测试依赖闭包变化不自动拒绝，而是作为评审触发项。
    """
    from . import env_integrity, lock_set

    found = lock_set.for_slice(conn, workflow_id, slice_key)
    if found is None:
        return None
    lock, step_id = found
    workspace = config.TASK_WORKSPACES_DIR / str(task_id)
    current = env_integrity.snapshot(workspace)
    delta = env_integrity.diff(lock.get("dependencies") or {}, current)
    existing = lock.get("dependency_integrity") or {}
    if not delta["changed"]:
        return existing or None
    if existing.get("current") == current:
        return existing
    signals: list[str] = []
    if delta["test_closure_changed"]:
        signals.append("dependency_test_closure_changed")
    if delta["production_changed"]:
        signals.append("dependency_production_changed")
    added = [*delta["production"]["added"], *delta["test"]["added"]]
    # pytest11 信号必须反映任务环境（wheelhouse / 任务 venv），而不是 Anvil
    # 服务器自身已安装的发行版。
    pytest11 = env_integrity.pytest11_signals(
        added, entry_points=env_integrity.task_entry_points(workspace))
    if pytest11:
        signals.append("dependency_pytest11_plugin")
    report = {
        "checked_at": now_iso(),
        "changed": True,
        "production_changed": delta["production_changed"],
        "test_closure_changed": delta["test_closure_changed"],
        "production": delta["production"],
        "test": delta["test"],
        "current": current,
        "signals": signals,
        "pytest11": pytest11,
        "counterfactual": {},
        "counterfactual_jobs": {},
    }
    if delta["production_changed"]:
        _create_counterfactual_jobs(
            conn, report=report, lock=lock, workflow_id=workflow_id,
            step_id=step_id, slice_key=slice_key, task_id=task_id,
            current=current, actor_role=actor_role, commit=commit)
    lock_set.set_dependency_integrity(conn, workflow_id, step_id, report)
    if commit:
        conn.commit()
    return report


def _create_counterfactual_jobs(conn, *, report: dict, lock: dict,
                                workflow_id: str, step_id: str,
                                slice_key: str, task_id: str,
                                current: dict,
                                actor_role: str | None,
                                commit: bool = True) -> None:
    """生产依赖变化：在 base 快照 + 新依赖集上重跑同一检查。"""
    from .slice_spec import test_checks

    snapshot = (lock.get("base_snapshot") or {}).get("path")
    row = conn.execute(
        "SELECT slice_spec_json FROM workflow_steps "
        "WHERE workflow_id=? AND step_id=?", (workflow_id, step_id)).fetchone()
    if not snapshot or row is None or not row["slice_spec_json"]:
        return
    try:
        parsed = json.loads(row["slice_spec_json"])
    except ValueError:
        return
    install = list(current.get("production") or [])
    for item in test_checks(parsed):
        check_id = f"{step_id}.{item['id']}"
        check: dict[str, Any] = {
            "id": f"{check_id}.counterfactual",
            "kind": "test",
            "pytest": item["pytest"],
        }
        if install:
            check["install"] = {"requirements": install}
        raw = {
            "task_id": task_id,
            "workflow_id": workflow_id,
            "slice_id": step_id,
            "reason": f"counterfactual for {check_id} with new dependencies",
            "check": check,
            "base_snapshot": snapshot,
            "counterfactual": {
                "workflow_id": workflow_id,
                "slice_key": slice_key,
                "check_id": check_id,
            },
        }
        if install:
            # 反事实重跑需要在 base 快照上安装新生产依赖；network=none 会让
            # pip 无法安装，批准后也必然变成 harness_error。人工审批门仍由
            # create_job 依据 install.network_required 触发。
            raw["network"] = "bridge"
        job = create_job(conn, spec_raw=raw, actor_role=actor_role,
                         actor_is_human=False, kind="check", commit=commit)
        report["counterfactual_jobs"][check_id] = job["id"]


def _check_quota(conn, *, task_id: str | None, actor_role: str | None) -> None:
    running_limit, queued_limit = 2, 20

    def _count(clause: str, value) -> tuple[int, int]:
        row = conn.execute(
            "SELECT "
            "SUM(CASE WHEN status='running' THEN 1 ELSE 0 END) AS running, "
            "SUM(CASE WHEN status IN ('queued','waiting_approval') THEN 1 ELSE 0 END) AS queued "
            f"FROM sandbox_jobs WHERE {clause}", (value,)).fetchone()
        return int(row["running"] or 0), int(row["queued"] or 0)

    checks = []
    if task_id:
        checks.append(("task", *_count("task_id=?", task_id)))
    if actor_role and actor_role != "human":
        checks.append(("role", *_count("created_by=?", actor_role)))
    for scope, running, queued in checks:
        if running >= running_limit:
            raise QuotaExceeded(f"{scope} has {running} running PoC jobs (limit {running_limit})")
        if queued >= queued_limit:
            raise QuotaExceeded(f"{scope} has {queued} queued PoC jobs (limit {queued_limit})")


def approve_job(conn, job_id: str, *, actor_role: str = "human",
                note: str | None = None) -> dict:
    row = conn.execute(
        "SELECT status FROM sandbox_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise LookupError("job not found")
    if row["status"] != "waiting_approval":
        raise ValueError("job is not waiting for approval")
    now = now_iso()
    cur = conn.execute(
        "UPDATE sandbox_jobs SET status='queued', approval_status='approved', "
        "approved_by=?, approved_at=?, approval_note=?, updated_at=? "
        "WHERE id=? AND status='waiting_approval'",
        (actor_role, now, note, now, job_id))
    if not cur.rowcount:
        raise ValueError("job is not waiting for approval")
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=actor_role, task_id=None,
            action="sandbox.job.approved",
            payload={"job_id": job_id, "note": note})
    except Exception:  # noqa: BLE001
        pass
    from . import human_todo_sources
    human_todo_sources.close(
        conn, "poc_job", object_id=job_id, action="approve",
        by=actor_role, note="poc_approved")
    conn.commit()
    return get_job(conn, job_id)  # type: ignore[return-value]


def reject_job(conn, job_id: str, *, actor_role: str = "human",
               note: str | None = None) -> dict:
    row = conn.execute(
        "SELECT status FROM sandbox_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise LookupError("job not found")
    if row["status"] != "waiting_approval":
        raise ValueError("job is not waiting for approval")
    now = now_iso()
    conn.execute(
        "UPDATE sandbox_jobs SET status='rejected', approval_status='rejected', "
        "approved_by=?, approved_at=?, approval_note=?, finished_at=?, updated_at=? "
        "WHERE id=? AND status='waiting_approval'",
        (actor_role, now, note, now, now, job_id))
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=actor_role, task_id=None,
            action="sandbox.job.rejected",
            payload={"job_id": job_id, "note": note})
    except Exception:  # noqa: BLE001
        pass
    from . import human_todo_sources
    human_todo_sources.close(
        conn, "poc_job", object_id=job_id, action="approve",
        by=actor_role, note="poc_rejected")
    conn.commit()
    return get_job(conn, job_id)  # type: ignore[return-value]


def list_jobs(conn, *, task_id: str | None = None,
              finding_id: str | None = None, status: str | None = None,
              kind: str | None = None, limit: int = 100) -> list[dict]:
    clauses: list[str] = []
    params: list = []
    if task_id:
        clauses.append("task_id=?"); params.append(task_id)
    if finding_id:
        clauses.append("finding_id=?"); params.append(finding_id)
    if status:
        clauses.append("status=?"); params.append(status)
    if kind:
        clauses.append("kind=?"); params.append(kind)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM sandbox_jobs{where} ORDER BY created_at DESC LIMIT ?",
        (*params, max(1, min(int(limit or 100), 500)))).fetchall()
    return [_job_dict(r) for r in rows if r is not None]  # type: ignore[misc]


def get_job(conn, job_id: str) -> dict | None:
    return _job_dict(conn.execute(
        "SELECT * FROM sandbox_jobs WHERE id=?", (job_id,)).fetchone())


def claim_next_job(conn, *, backend: str | None = None) -> dict | None:
    row = conn.execute(
        "SELECT * FROM sandbox_jobs WHERE status='queued' "
        "ORDER BY created_at, id LIMIT 1").fetchone()
    if row is None:
        return None
    native = sandbox_jobs.container_name(row["id"])
    paths = sandbox_jobs.job_paths(row["id"])
    now = now_iso()
    cur = conn.execute(
        "UPDATE sandbox_jobs SET status='running', started_at=?, updated_at=?, "
        "native_job_id=?, log_dir=?, artifact_dir=?, backend=COALESCE(?, backend) "
        "WHERE id=? AND status='queued'",
        (now, now, native, str(paths.logs), str(paths.artifacts),
         backend, row["id"]))
    conn.commit()
    if not cur.rowcount:
        return None
    return get_job(conn, row["id"])


def record_execution(conn, job_id: str, execution) -> bool:
    row = conn.execute(
        "SELECT id, kind, status, task_id, created_by, spec_json "
        "FROM sandbox_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None or row["status"] != "running":
        return False  # 已取消/被接管；不得覆盖
    now = now_iso()
    conn.execute("DELETE FROM sandbox_job_phases WHERE job_id=?", (job_id,))
    for phase in execution.phases:
        conn.execute(
            "INSERT INTO sandbox_job_phases "
            "(job_id, seq, phase, name, cmd, status, exit_code, signal, "
            " timed_out, duration_ms, started_at, finished_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, phase["seq"], phase["phase"], phase["name"],
             phase["name"], phase["status"], phase.get("exit_code"),
             phase.get("signal"), 1 if phase.get("timed_out") else 0,
             phase.get("duration_ms"), execution.started_at, execution.finished_at))
    conn.execute("DELETE FROM sandbox_job_artifacts WHERE job_id=?", (job_id,))
    for artifact in execution.artifacts:
        conn.execute(
            "INSERT INTO sandbox_job_artifacts "
            "(job_id, rel_path, size_bytes, sha256, created_at) "
            "VALUES (?,?,?,?,?)",
            (job_id, artifact["rel_path"], artifact["size_bytes"],
             artifact["sha256"], now))
    conn.execute(
        "UPDATE sandbox_jobs SET status=?, finished_at=?, exit_code=?, signal=?, "
        "failure_reason=?, evidence_json=?, log_dir=?, artifact_dir=?, updated_at=? "
        "WHERE id=? AND status='running'",
        (execution.status, execution.finished_at, execution.exit_code,
         execution.signal, execution.failure_reason,
         json.dumps(execution.evidence, ensure_ascii=False),
         execution.log_dir, execution.artifact_dir, now, job_id))
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=row["created_by"], task_id=row["task_id"],
            action=("sandbox.job.succeeded" if execution.status == "succeeded"
                    else "sandbox.job.failed"),
            payload={"job_id": job_id, "status": execution.status,
                     "failure_reason": execution.failure_reason,
                     "exit_code": execution.exit_code,
                     "signal": execution.signal})
    except Exception:  # noqa: BLE001
        pass
    _record_lock_baseline(conn, row, execution)
    _record_counterfactual(conn, row, execution)
    if row["kind"] == "check":
        try:
            from . import check_ledger
            check_ledger.record_check_run(conn, row, execution)
        except Exception:  # noqa: BLE001 —— 台账失败不得影响取证
            pass
    conn.commit()
    return True


def _record_lock_baseline(conn, row, execution) -> None:
    """红跑 collect 完成后把测试数基线回填到对应切片的锁定集合。"""
    try:
        spec = json.loads(row["spec_json"] or "{}")
    except (TypeError, ValueError):
        return
    ref = spec.get("lock_ref")
    if not isinstance(ref, dict):
        return
    check = (execution.evidence or {}).get("check") or {}
    baseline = check.get("collected_baseline")
    try:
        from . import lock_set
        lock_set.update_check_baseline(
            conn, workflow_id=ref.get("workflow_id"),
            step_id=ref.get("step_id"), check_id=check.get("check_id"),
            baseline=baseline, env_hash=check.get("env_hash"),
            dependency_digest=check.get("dependency_digest"))
    except Exception:  # noqa: BLE001 —— 基线回填失败不得影响取证
        pass


def _record_counterfactual(conn, row, execution) -> None:
    """反事实重跑结论：通过=检查失效；仍红=保留；harness=升级人工。"""
    try:
        spec = json.loads(row["spec_json"] or "{}")
    except (TypeError, ValueError):
        return
    ref = spec.get("counterfactual")
    if not isinstance(ref, dict):
        return
    check = (execution.evidence or {}).get("check") or {}
    if check.get("status") == "passed":
        outcome, signal = "check_invalid", "dependency_counterfactual_passed"
    elif check.get("classification") == "valid_red":
        outcome, signal = "still_red", None
    else:
        outcome, signal = ("harness_error",
                            "dependency_counterfactual_harness_error")
    try:
        from . import lock_set
        found = lock_set.for_slice(
            conn, str(ref.get("workflow_id") or ""),
            str(ref.get("slice_key") or ""))
    except Exception:  # noqa: BLE001 —— 回填失败不得影响取证
        return
    if found is None:
        return
    lock, step_id = found
    integrity = lock.get("dependency_integrity") or {}
    entry = {
        "outcome": outcome,
        "check_id": ref.get("check_id"),
        "run_id": check.get("run_id"),
        "classification": check.get("classification"),
        "cause": check.get("cause"),
        "env_hash": check.get("env_hash"),
        "finished_at": now_iso(),
    }
    integrity.setdefault("counterfactual", {})[
        str(ref.get("check_id") or "")] = entry
    signals = list(integrity.get("signals") or [])
    if signal and signal not in signals:
        signals.append(signal)
    integrity["signals"] = signals
    lock_set.set_dependency_integrity(
        conn, str(ref.get("workflow_id")), step_id, integrity)


def fail_job(conn, job_id: str, reason: str) -> None:
    now = now_iso()
    row = conn.execute(
        "SELECT id, kind, task_id, created_by, spec_json FROM sandbox_jobs WHERE id=?",
        (job_id,)).fetchone()
    conn.execute(
        "UPDATE sandbox_jobs SET status='failed', failure_reason=?, "
        "finished_at=?, updated_at=? WHERE id=? AND status IN ('queued','running')",
        (reason[:500], now, now, job_id))
    if row is not None and row["kind"] == "check":
        try:
            from . import check_ledger
            check_ledger.record_failed_run(conn, row, reason)
        except Exception:  # noqa: BLE001 —— 台账失败不得影响失败落库
            pass
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=row["created_by"] if row else None,
            task_id=row["task_id"] if row else None,
            action="sandbox.job.failed",
            payload={"job_id": job_id, "failure_reason": reason[:500]})
    except Exception:  # noqa: BLE001
        pass
    conn.commit()


def _kill_job_runner(job: dict) -> None:
    runner = strict_backend.select_runner()[0]
    if getattr(runner, "name", None) == "docker":
        docker_backend.kill_container(job.get("native_job_id"))
    elif hasattr(runner, "kill"):
        runner.kill(job.get("id"))


def kill_job_runner(job: dict) -> None:
    """Best-effort kill of a running job's process.

    Callers own the DB transition so the kill can happen inside their
    transaction (e.g. replan cancellation).
    """
    _kill_job_runner(job)


def cancel_job(conn, job_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM sandbox_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise LookupError("job not found")
    now = now_iso()
    if row["status"] in (job_status.QUEUED, job_status.WAITING_APPROVAL):
        conn.execute(
            "UPDATE sandbox_jobs SET status=?, failure_reason=?, finished_at=?, "
            "updated_at=? WHERE id=? AND status IN (?,?)",
            (job_status.CANCELED, job_status.CANCELED, now, now, job_id,
             job_status.QUEUED, job_status.WAITING_APPROVAL))
        conn.commit()
    elif row["status"] == job_status.RUNNING:
        try:
            _kill_job_runner(dict(row))
        except Exception:  # noqa: BLE001 —— 取消失败仍要落状态
            pass
        conn.execute(
            "UPDATE sandbox_jobs SET status=?, failure_reason=?, finished_at=?, "
            "updated_at=? WHERE id=? AND status=?",
            (job_status.CANCELED, job_status.CANCELED, now, now, job_id,
             job_status.RUNNING))
        conn.commit()
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=None, task_id=None, action="sandbox.job.canceled",
            payload={"job_id": job_id})
    except Exception:  # noqa: BLE001
        pass
    return get_job(conn, job_id)


def _normalize_legacy_canceled_jobs(conn, now: str) -> None:
    """Rewrite historical double-l cancellations to the canonical terminal row.

    Replan used to write ``cancelled`` without ``finished_at``; retention cleanup
    only collects canonical rows with a finish time, so without this one-way
    rewrite those directories would never be reclaimed.
    """
    conn.execute(
        "UPDATE sandbox_jobs SET status=?, "
        "finished_at=COALESCE(finished_at, updated_at, created_at, ?), "
        "failure_reason=COALESCE(failure_reason, ?), updated_at=? "
        "WHERE status=?",
        (job_status.CANCELED, now, job_status.CANCELED, now,
         job_status.LEGACY_CANCELLED))


def reconcile_jobs_startup(conn) -> None:
    now = now_iso()
    try:
        conn.execute(
            "UPDATE sandbox_jobs SET status=?, "
            "failure_reason='controller_restart', finished_at=?, updated_at=? "
            "WHERE status=?", (job_status.FAILED, now, now, job_status.RUNNING))
        _normalize_legacy_canceled_jobs(conn, now)
        conn.commit()
    except sqlite3.OperationalError:
        pass
    try:
        from ..sandbox.backends.wsl_direct import WSLDirectRunner

        WSLDirectRunner().reconcile_orphans()
    except Exception:  # noqa: BLE001 —— 启动清理失败不影响服务启动
        pass


def job_view(conn, job_id: str) -> dict | None:
    job = get_job(conn, job_id)
    if job is None:
        return None
    job["phases"] = [dict(r) for r in conn.execute(
        "SELECT * FROM sandbox_job_phases WHERE job_id=? ORDER BY seq",
        (job_id,)).fetchall()]
    job["artifacts"] = [dict(r) for r in conn.execute(
        "SELECT * FROM sandbox_job_artifacts WHERE job_id=? ORDER BY rel_path",
        (job_id,)).fetchall()]
    return job


def job_log(conn, job_id: str, *, tail_bytes: int = 200_000) -> dict:
    job = get_job(conn, job_id)
    if job is None:
        raise LookupError("job not found")
    log_dir = job.get("log_dir")
    path = (Path(log_dir) if log_dir else
            config.SANDBOX_JOBS_DIR / job_id / "logs") / "container.log"
    if not path.exists():
        return {"job_id": job_id, "exists": False, "content": ""}
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - max(1, tail_bytes)))
        data = fh.read()
    return {"job_id": job_id, "exists": True,
            "truncated": size > len(data),
            "content": data.decode("utf-8", errors="replace")}


def job_artifacts(conn, job_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM sandbox_job_artifacts WHERE job_id=? ORDER BY rel_path",
        (job_id,)).fetchall()]


def artifacts_for_finding(conn, *, task_id: str, finding_id: str) -> list[dict]:
    """该 finding 名下 POC 作业及其产物；单条聚合查询，按 job 分组。

    只按 ``finding_id`` 精确匹配（不按 step/file_path 反查），确保一个 finding
    只能看到自己的产物；check 作业（``finding_id`` 恒为 NULL）不参与归集。
    """
    rows = conn.execute(
        "SELECT j.id AS job_id, j.status AS job_status, j.profile AS job_profile, "
        "j.tier AS job_tier, j.sandbox_tier AS job_sandbox_tier, "
        "j.created_at AS job_created_at, j.finished_at AS job_finished_at, "
        "a.job_id AS artifact_job_id, a.rel_path, a.size_bytes, a.sha256, "
        "a.removed_at, a.created_at AS artifact_created_at "
        "FROM sandbox_jobs j "
        "LEFT JOIN sandbox_job_artifacts a ON a.job_id=j.id "
        "WHERE j.task_id=? AND j.finding_id=? AND j.kind='poc' "
        "ORDER BY j.created_at DESC, j.id DESC, a.rel_path",
        (task_id, finding_id)).fetchall()
    jobs: dict[str, dict] = {}
    order: list[str] = []
    for row in rows:
        job_id = str(row["job_id"])
        job = jobs.get(job_id)
        if job is None:
            job = {
                "id": job_id,
                "poc_job_id": job_id,
                "sandbox_tier": (
                    row["job_sandbox_tier"] or row["job_tier"] or "standard"),
                "status": str(row["job_status"]),
                "profile": row["job_profile"],
                "created_at": row["job_created_at"],
                "finished_at": row["job_finished_at"],
                "artifacts": [],
            }
            jobs[job_id] = job
            order.append(job_id)
        if row["artifact_job_id"] is not None and row["rel_path"] is not None:
            job["artifacts"].append({
                "job_id": job_id,
                "rel_path": str(row["rel_path"]),
                "size_bytes": int(row["size_bytes"] or 0),
                "sha256": row["sha256"],
                "removed_at": row["removed_at"],
                "created_at": row["artifact_created_at"],
            })
    return [jobs[job_id] for job_id in order]


def cleanup_task_jobs(conn, task_id: str) -> int:
    """任务归档/删除：取消活跃作业并删除产物/日志目录（保留元数据与 evidence）。"""
    try:
        rows = conn.execute(
            "SELECT id, status FROM sandbox_jobs WHERE task_id=?", (task_id,)
        ).fetchall()
    except sqlite3.OperationalError:
        return 0
    removed = 0
    for row in rows:
        if row["status"] in job_status.ACTIVE_JOB_STATUSES:
            try:
                cancel_job(conn, row["id"])
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(config.SANDBOX_JOBS_DIR / row["id"], ignore_errors=True)
        conn.execute(
            "UPDATE sandbox_job_artifacts SET removed_at=? "
            "WHERE job_id=? AND removed_at IS NULL",
            (now_iso(), row["id"]))
        removed += 1
    conn.commit()
    return removed


def cleanup_orphans(conn, *, now: object = None) -> dict:
    """每日清理：过期作业目录、过期实例目录；保留 DB 元数据。"""
    now_dt = parse_utc(now) if now is not None else None
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    now_text = now_dt.isoformat()
    jobs = 0
    try:
        _normalize_legacy_canceled_jobs(conn, now_text)
        rows = conn.execute(
            "SELECT id, finished_at FROM sandbox_jobs "
            f"WHERE status IN ({job_status.sql_list(job_status.CLEANUP_JOB_STATUSES)}) "
            "AND finished_at IS NOT NULL").fetchall()
        for row in rows:
            finished = str(row["finished_at"] or "")
            if _older_than_days(
                    finished, config.SANDBOX_JOB_RETENTION_DAYS, now=now_dt):
                job_dir = config.SANDBOX_JOBS_DIR / row["id"]
                existed = job_dir.exists()
                if existed:
                    shutil.rmtree(job_dir, ignore_errors=True)
                conn.execute(
                    "UPDATE sandbox_job_artifacts SET removed_at=? "
                    "WHERE job_id=? AND removed_at IS NULL", (now_text, row["id"]))
                if existed:
                    jobs += 1
    except sqlite3.OperationalError:
        pass
    instances = 0
    try:
        rows = conn.execute(
            "SELECT id, role_slug, root_dir, ended_at FROM sandbox_instances "
            "WHERE status IN ('exited','killed','stale') AND ended_at IS NOT NULL"
        ).fetchall()
        for row in rows:
            if not _older_than_days(
                    str(row["ended_at"] or ""),
                    config.SANDBOX_INSTANCE_RETENTION_DAYS, now=now_dt):
                continue
            root = row["root_dir"]
            if root:
                root_path = Path(root)
                existed = root_path.exists()
                if existed:
                    shutil.rmtree(root_path, ignore_errors=True)
                if existed:
                    instances += 1
    except sqlite3.OperationalError:
        pass
    conn.commit()
    return {"jobs": jobs, "instances": instances}


def _older_than_days(stamp: str, days: int, *, now: object = None) -> bool:
    if not stamp:
        return False
    parsed = parse_utc(stamp)
    if parsed is None:
        return False
    now_dt = parse_utc(now) if now is not None else None
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    return parsed < now_dt - timedelta(days=max(0, days))


def artifact_file(conn, job_id: str, rel_path: str) -> Path:
    row = conn.execute(
        "SELECT * FROM sandbox_job_artifacts WHERE job_id=? AND rel_path=?",
        (job_id, rel_path)).fetchone()
    job = get_job(conn, job_id)
    if row is None or job is None or not job.get("artifact_dir"):
        raise LookupError("artifact not found")
    base = Path(job["artifact_dir"]).resolve()
    target = (base / rel_path).resolve()
    if base != target and base not in target.parents:
        raise LookupError("artifact not found")
    if target.is_symlink() or not target.is_file():
        raise LookupError("artifact not found")
    return target


# ---- 资源 supervisor -------------------------------------------------------

_supervisor_thread: threading.Thread | None = None
_supervisor_stop = threading.Event()
_last_disk_check: dict[str, float] = {}


def start_supervisor() -> None:
    global _supervisor_thread
    if not config.SANDBOX_ENABLED:
        return
    if _supervisor_thread is not None and _supervisor_thread.is_alive():
        return
    _supervisor_stop.clear()
    _supervisor_thread = threading.Thread(
        target=_supervisor_loop, name="anvil-sandbox-supervisor", daemon=True)
    _supervisor_thread.start()


def stop_supervisor() -> None:
    _supervisor_stop.set()
    thread = _supervisor_thread
    if thread is not None:
        thread.join(timeout=2)


def _supervisor_loop() -> None:
    while not _supervisor_stop.wait(config.SANDBOX_SAMPLE_INTERVAL_SECONDS):
        try:
            conn = open_conn(config.SQLITE_PATH)
        except Exception:  # noqa: BLE001
            continue
        try:
            sample_active(conn)
        except Exception:  # noqa: BLE001 —— 监控线程不能崩
            logger.debug("sandbox supervisor tick failed", exc_info=True)
        finally:
            conn.close()


def sample_active(conn, *, now: float | None = None) -> int:
    """采样活跃实例；超限杀树、标记 killed、失败对应 run。返回 breach 数。

    每个 tick 最多采样一次进程表，所有实例从同一快照派生进程树。
    """
    now = now or time.time()
    try:
        rows = conn.execute(
            "SELECT * FROM sandbox_instances WHERE status='running' AND pid IS NOT NULL"
        ).fetchall()
    except sqlite3.OperationalError:
        return 0
    table = None
    table_loaded = False
    breaches = 0
    for row in rows:
        backend = get_backend_by_name(row["backend"])
        try:
            caps = backend.capabilities()
        except Exception:  # noqa: BLE001
            caps = None
        if caps is not None and caps.resource_caps:
            continue  # Job Object / 容器已有硬限
        pid = int(row["pid"] or 0)
        if pid <= 0:
            continue
        if not table_loaded:
            table = sandbox_monitor.sample_table()
            table_loaded = True
        sample = table.tree(pid) if table is not None else None
        if not sample:
            continue
        disk = None
        disk_limit = int(row["disk_limit_mib"] or 0)
        root = row["workspace_path"] or row["root_dir"]
        if disk_limit and root:
            last = _last_disk_check.get(row["id"], 0)
            if now - last >= 60:
                disk = sandbox_monitor.disk_mib(root)
                _last_disk_check[row["id"]] = now
        peak = _merge_peak(row["peak_json"], sample, disk)
        reason = None
        if int(row["rss_limit_mib"] or 0) and sample["rss_mib"] > int(row["rss_limit_mib"]):
            reason = "resource_rss"
        elif int(row["pids_limit"] or 0) and sample["pids"] > int(row["pids_limit"]):
            reason = "resource_pids"
        elif disk_limit and disk is not None and disk > disk_limit:
            reason = "resource_disk"
        conn.execute(
            "UPDATE sandbox_instances SET peak_json=?, updated_at=? WHERE id=?",
            (peak, now_iso(), row["id"]))
        if reason:
            breaches += 1
            _kill_breached(conn, row, reason, peak, sample, disk)
    conn.commit()
    return breaches


def _merge_peak(raw: str | None, sample: dict, disk: int | None) -> str:
    try:
        peak = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        peak = {}
    peak["rss_mib"] = max(int(peak.get("rss_mib") or 0), int(sample.get("rss_mib") or 0))
    peak["pids"] = max(int(peak.get("pids") or 0), int(sample.get("pids") or 0))
    if disk is not None:
        peak["disk_mib"] = max(int(peak.get("disk_mib") or 0), int(disk))
    peak["sampled_at"] = now_iso()
    return json.dumps(peak, ensure_ascii=False)


def _kill_breached(conn, row, reason: str, peak: str,
                   sample: dict, disk: int | None) -> None:
    _kill_pid(row)
    now = now_iso()
    conn.execute(
        "UPDATE sandbox_instances SET status='killed', exit_reason=?, peak_json=?, "
        "ended_at=?, updated_at=? WHERE id=? AND status='running'",
        (reason, peak, now, now, row["id"]))
    run = None
    try:
        from . import runs as runs_service
        run = conn.execute(
            "SELECT id, task_id FROM runs WHERE sandbox_instance_id=? "
            "AND status IN "
            f"({run_status.sql_list(run_status.DISPATCHABLE_RUN_STATUSES)}) "
            "ORDER BY started_at DESC LIMIT 1", (row["id"],)).fetchone()
        if run is not None:
            runs_service.set_status(
                conn, run["id"], "failed", ended_at=now,
                failure_class=f"sandbox_{reason}",
                from_statuses=run_status.ACTIVE_RUN_STATUSES)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import ledger
        ledger.emit_audit(
            conn, role_slug=row["role_slug"],
            task_id=run["task_id"] if run is not None else None,
            action="sandbox.instance.breached",
            payload={"instance_id": row["id"], "reason": reason,
                     "sample": sample, "disk_mib": disk,
                     "run_id": run["id"] if run is not None else None},
        )
    except Exception:  # noqa: BLE001
        pass


def _kill_pid(row) -> None:
    pid = int(row["pid"] or 0)
    if pid <= 0:
        return
    backend_name = row["backend"]
    if backend_name in ("host", "seatbelt"):
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        return
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True, timeout=10)
    except Exception:  # noqa: BLE001
        pass
