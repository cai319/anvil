"""资源 supervisor（M1）：超限杀进程树并失败对应 run。"""
from __future__ import annotations

import subprocess
import sys
import time

from anvil import config
from anvil.db import connect
from anvil.services import runs as runs_service
from anvil.services import sandbox


def test_supervisor_kills_resource_breach(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        run = runs_service.create_run(conn, "qa-role", task_id=None)
        runs_service.set_status(conn, run["id"], "running")
        iid = sandbox.create_instance(
            conn, role_slug="qa-role", scope_kind="role_session",
            scope_id="k", backend="host",
            rss_limit_mib=1, pids_limit=256,
            workspace_path=str(tmp_path))
        sandbox.bind_instance(
            conn, iid, pid=proc.pid, native_handle=f"pid:{proc.pid}")
        runs_service.set_sandbox_instance(conn, run["id"], iid)

        # 刚启动的 Python 进程 RSS 可能还是 0；等它真正分配内存再采样。
        from anvil.sandbox import monitor as _monitor
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            sample = _monitor.sample_tree(proc.pid)
            if sample and sample["rss_mib"] > 1:
                break
            time.sleep(0.05)
        assert sandbox.sample_active(conn) == 1

        row = conn.execute(
            "SELECT * FROM sandbox_instances WHERE id=?", (iid,)).fetchone()
        assert row["status"] == "killed"
        assert row["exit_reason"] == "resource_rss"
        rr = conn.execute(
            "SELECT status, failure_class FROM runs WHERE id=?",
            (run["id"],)).fetchone()
        assert rr["status"] == "failed"
        assert (rr["failure_class"] or "").startswith("sandbox_")
        deadline = time.monotonic() + 5
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
        conn.close()


def test_supervisor_keeps_instance_within_limits(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        iid = sandbox.create_instance(
            conn, role_slug="qa-role", scope_kind="role_session",
            scope_id="k2", backend="host",
            rss_limit_mib=4096, pids_limit=256,
            workspace_path=str(tmp_path))
        sandbox.bind_instance(
            conn, iid, pid=proc.pid, native_handle=f"pid:{proc.pid}")
        assert sandbox.sample_active(conn) == 0
        row = conn.execute(
            "SELECT * FROM sandbox_instances WHERE id=?", (iid,)).fetchone()
        assert row["status"] == "running"
        assert row["peak_json"] != "{}"
    finally:
        if proc.poll() is None:
            proc.kill()
        conn.close()


def test_process_table_derives_multiple_trees_from_one_snapshot():
    from anvil.sandbox.monitor import ProcessTable

    # 100 是根，101 是它的子进程；200 是另一棵独立的树。
    table = ProcessTable(
        rss_kb={100: 1024, 101: 2048, 200: 4096},
        children={100: [101]},
    )
    assert table.tree(100) == {"rss_mib": 3, "pids": 2}
    assert table.tree(200) == {"rss_mib": 4, "pids": 1}
    assert table.tree(999) is None


def test_supervisor_samples_process_table_once_per_tick(tmp_path, monkeypatch):
    conn = connect(str(tmp_path / "t.db"))
    procs = [
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        for _ in range(2)
    ]
    try:
        iids = []
        for idx, proc in enumerate(procs):
            iid = sandbox.create_instance(
                conn, role_slug="qa-role", scope_kind="role_session",
                scope_id=f"single-{idx}", backend="host",
                rss_limit_mib=4096, pids_limit=256,
                workspace_path=str(tmp_path))
            sandbox.bind_instance(
                conn, iid, pid=proc.pid, native_handle=f"pid:{proc.pid}")
            iids.append(iid)

        calls = {"count": 0}
        real_sample_table = sandbox.sandbox_monitor.sample_table

        def counting_sample_table():
            calls["count"] += 1
            return real_sample_table()

        monkeypatch.setattr(
            sandbox.sandbox_monitor, "sample_table", counting_sample_table)

        assert sandbox.sample_active(conn) == 0
        # 两个实例共享同一个 tick 的进程表快照。
        assert calls["count"] == 1
        for iid in iids:
            row = conn.execute(
                "SELECT * FROM sandbox_instances WHERE id=?", (iid,)).fetchone()
            assert row["status"] == "running"
            assert row["peak_json"] != "{}"
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
        conn.close()


def test_supervisor_sample_interval_is_15_to_30_seconds():
    assert 15 <= config.SANDBOX_SAMPLE_INTERVAL_SECONDS <= 30
