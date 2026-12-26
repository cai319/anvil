"""monitor phase domain (#191)."""
from __future__ import annotations

from .. import config, diagnostics
from .. import shutdown as shutdown_service
from ..platform import factory
from ..services import run_delivery
from . import elapsed_seconds


class MonitorPhases:
    def _monitor(self, conn) -> None:
        # 干净停机早退：活跃 run 由 suspend_active 统一挂起，不判失败。
        if self._stop.is_set() or shutdown_service.is_shutting_down():
            return
        pm = factory.get_platform()[0]
        rows = conn.execute(
            "SELECT id, task_id, cycle_key AS cycle_key, "
            "step_id, stage, native_session_id, started_at, timeout_seconds "
            "FROM runs WHERE status='running' AND native_session_id IS NOT NULL"
        ).fetchall()
        # A bad probe is not an exit. Report once per uninterrupted outage
        # and keep monitoring every other run, including on the same role.
        previous = getattr(self, "_unknown_probes", set())
        unknown: set[str] = set()
        self._unknown_probes = unknown

        def probe_failed(run_id: str, kind: str) -> None:
            unknown.add(run_id)
            if run_id not in previous:
                diagnostics.record("WARNING", "scheduler", "probe_unknown",
                                   run_id=run_id, reason=kind)

        for r in rows:
            if not r["native_session_id"]:
                continue
            timeout = r["timeout_seconds"] or config.RUN_TIMEOUT_SECONDS
            # 常驻会话（rs:<role>）：进程空闲等待是正常态，只有「忙」超时才回收。
            sid = r["native_session_id"]
            if sid.startswith("rs:"):
                role = sid[3:]
                mgr = self._get_daemon()
                try:
                    st = mgr.status(role) if mgr else {"alive": False}
                except Exception:  # noqa: BLE001 — isolate runtime adapter failures
                    probe_failed(r["id"], "daemon")
                    continue
                if st.get("switching"):
                    # 计划内上下文切换中：旧进程已退出、新进程尚未拉起，不是故障。
                    continue
                timed_out = (st.get("current_run_id") == r["id"]
                             and st.get("busy_since")
                             and elapsed_seconds(st["busy_since"]) > timeout)
                if not st.get("alive") or timed_out:
                    # Only the delivery owner may handle a broken pipe or
                    # detach the child for a write timeout. A resumed run can
                    # still carry the previous turn's native ID and timestamps.
                    delivery = run_delivery.active_for_run(conn, r["id"])
                    if delivery and delivery["status"] == run_delivery.DELIVERING:
                        continue
                    # The worker may already have scheduled a retry or started
                    # a new turn while the probe was running.
                    if not conn.execute(
                            "SELECT 1 FROM runs WHERE id=? AND status='running' "
                            "AND native_session_id=? AND started_at IS ?",
                            (r["id"], sid, r["started_at"])).fetchone():
                        continue
                if not st.get("alive"):
                    # 常驻进程刚拉起时，daemon 可能尚未登记 pid/proc；此时 status
                    # 会短暂返回 dead，但进程其实已经开始工作。宽限期内不判死，
                    # 否则会把正在规划的 run 误标 agent_exit_process。
                    if elapsed_seconds(r["started_at"]) < config.RUN_DEAD_GRACE_SECONDS:
                        continue
                    env_error = st.get("runtime_env_error")
                    payload = {
                        "exit_code": 1,
                        "failure_class": ("runtime_env_error" if env_error
                                          else "agent_exit_process"),
                        "observed_started_at": r["started_at"],
                    }
                    if env_error:
                        payload["failure_message"] = str(env_error)
                    self._pump(r["id"], "process_exit", payload)
                    continue
                # 只有 daemon 真正绑定的 current_run 才拥有这个进程的 busy 计时。
                # 仅比较 task_id 不够：同一 task 可能有两个 run，global run 也没有 task_id。
                if st.get("current_run_id") != r["id"]:
                    continue
                if timed_out:
                    # 超时失败也按“新上下文重试”：终止常驻进程并清当前任务槽，
                    # 避免下一次唤醒继续 --resume 卡死的上下文；其它任务上下文保留。
                    # 换新上下文，但注入 CIC（记忆/工作流决策/知识快照），
                    # 避免自动恢复后的新会话对历史一无所知。
                    mgr.reset_session(  # type: ignore[union-attr]
                        role, cic=True, task_id=r["task_id"],
                        slice_key=r["cycle_key"],
                        slice_id=str(r["step_id"] or "").strip() or None,
                        stage=r["stage"])
                    self._pump(r["id"], "process_exit", {
                        "exit_code": 1, "failure_class": "platform_timeout",
                        "observed_started_at": r["started_at"],
                    })
                continue
            # 超时回收（P0-2）：run 级 timeout_seconds（spawn 时冻结自运行时 YAML）优先，
            # RUN_TIMEOUT_SECONDS 仅作未冻结时的兜底。续跑已重置 started_at（P0-1）。
            if elapsed_seconds(r["started_at"]) > timeout:
                try:
                    pm.terminate(r["native_session_id"])
                except Exception:  # noqa: BLE001
                    pass
                self._pump(r["id"], "process_exit", {
                    "exit_code": 1, "failure_class": "platform_timeout",
                    "observed_started_at": r["started_at"],
                })
                continue
            try:
                probe = pm.probe(r["native_session_id"])
            except Exception:  # noqa: BLE001
                probe_failed(r["id"], "process")
                continue
            if not probe.alive:
                self._pump(r["id"], "process_exit", {
                    "exit_code": probe.exit_code,
                    "observed_started_at": r["started_at"],
                })

