"""#138 run 状态 CAS 与终态守卫：投影/提交/评审不得复活或覆盖并发终态。

覆盖：
- 投影只允许 created/projecting/suspended -> projecting；终态 run 不被拉起；
- 取消（DELETE /runs/{id} / abandoned 写）与投影并发时取消生效；
- 提交与取消并发时只有一方生效，终态不可逆；
- 评审 approve/reject 不得覆盖已取消的 run。
"""
from __future__ import annotations

import pytest

from anvil.db import open_conn
from anvil.services import runs as runs_service

from tests.graph.conftest import make_env

TERMINAL = ("completed", "failed", "abandoned")


@pytest.fixture
def conn(tmp_path):
    from anvil.db import connect
    c = connect(str(tmp_path / "cas.db"))
    yield c
    c.close()


def _mk_run(env, *, status="created", sid=None, role="dev"):
    """直插 run（create_run 后改状态），用于定向竞态场景。"""
    conn = open_conn(env["db_path"])
    try:
        run = runs_service.create_run(conn, role)
        conn.execute(
            "UPDATE runs SET status=?, native_session_id=? WHERE id=?",
            (status, sid, run["id"]))
        conn.commit()
        return run["id"]
    finally:
        conn.close()


def _get(env, rid):
    conn = open_conn(env["db_path"])
    try:
        return runs_service.get_run(conn, rid)
    finally:
        conn.close()


def _set(env, rid, status, **kw):
    conn = open_conn(env["db_path"])
    try:
        return runs_service.set_status(conn, rid, status, **kw)
    finally:
        conn.close()


# ---- 投影不得复活/降级 ------------------------------------------------

@pytest.mark.parametrize("status", TERMINAL)
def test_projection_does_not_revive_terminal_run(tmp_path, monkeypatch, status):
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status=status)

    env["orch"].pump(env["db_path"], rid, "wake", {})

    assert _get(env, rid)["status"] == status
    assert env["fake"].spawned == []  # 没有拉起进程


def test_projection_does_not_downgrade_running_run(tmp_path, monkeypatch):
    """投影 CAS 只允许 created/projecting/suspended；并发进入 running 后不得回写 projecting。"""
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status="running")

    env["orch"].pump(env["db_path"], rid, "wake", {})

    assert _get(env, rid)["status"] == "running"


# ---- 取消 vs 投影 -----------------------------------------------------

def test_cancel_wins_over_concurrent_projection(tmp_path, monkeypatch):
    """投影写 projecting 前，取消（abandoned）已落库：投影 CAS 必须失败，终态保持。"""
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status="created")

    real = runs_service.set_status
    state = {"injected": False}

    def racing(conn, run_id, status, **kw):
        if run_id == rid and status == "projecting" and not state["injected"]:
            state["injected"] = True
            other = open_conn(env["db_path"])
            try:
                real(other, rid, "abandoned", ended_at="2026-01-01T00:00:00+00:00")
            finally:
                other.close()
        return real(conn, run_id, status, **kw)

    monkeypatch.setattr(runs_service, "set_status", racing)
    env["orch"].pump(env["db_path"], rid, "wake", {})

    assert state["injected"] is True
    assert _get(env, rid)["status"] == "abandoned"
    assert env["fake"].spawned == []


# ---- 提交 vs 取消 -----------------------------------------------------

def test_cancel_prevents_concurrent_submit(tmp_path, monkeypatch):
    """提交写 submitted 前，取消（abandoned）已落库：提交 CAS 失败，终态不可逆。"""
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status="running", sid="pg:12345")

    real = runs_service.set_status
    state = {"injected": False}

    def racing(conn, run_id, status, **kw):
        if run_id == rid and status == "submitted" and not state["injected"]:
            state["injected"] = True
            other = open_conn(env["db_path"])
            try:
                real(other, rid, "abandoned", ended_at="2026-01-01T00:00:00+00:00")
            finally:
                other.close()
        return real(conn, run_id, status, **kw)

    monkeypatch.setattr(runs_service, "set_status", racing)
    env["orch"].pump(env["db_path"], rid, "submit", {})

    assert state["injected"] is True
    assert _get(env, rid)["status"] == "abandoned"


def test_submit_only_from_running(tmp_path, monkeypatch):
    """suspended/created 的 run 不能被 submit 推进到 submitted。"""
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status="suspended")

    env["orch"].pump(env["db_path"], rid, "submit", {})

    assert _get(env, rid)["status"] == "suspended"


def test_cancel_after_submit_abandons_run(tmp_path, monkeypatch):
    """提交先发生（进入评审），随后取消仍可把非终态 run 转 abandoned（顺序化）。"""
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status="running")

    env["orch"].pump(env["db_path"], rid, "submit", {})
    assert _get(env, rid)["status"] in ("submitted", "reviewing")

    from anvil import run_status
    assert _set(env, rid, "abandoned", ended_at="2026-01-01T00:00:00+00:00",
                from_statuses=run_status.ACTIVE_RUN_STATUSES) is True
    assert _get(env, rid)["status"] == "abandoned"


# ---- 评审不得复活已取消的 run -----------------------------------------

def test_review_approve_does_not_revive_cancelled_run(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status="running")

    env["orch"].pump(env["db_path"], rid, "submit", {})
    # 并发取消先落库
    _set(env, rid, "abandoned", ended_at="2026-01-01T00:00:00+00:00")

    env["orch"].resume_review(env["db_path"], rid, approve=True)

    assert _get(env, rid)["status"] == "abandoned"


def test_review_reject_does_not_revive_cancelled_run(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rid = _mk_run(env, status="running")

    env["orch"].pump(env["db_path"], rid, "submit", {})
    _set(env, rid, "abandoned", ended_at="2026-01-01T00:00:00+00:00")

    env["orch"].resume_review(env["db_path"], rid, approve=False)

    assert _get(env, rid)["status"] == "abandoned"


# ---- 终态不可逆（写原语） ---------------------------------------------

@pytest.mark.parametrize("terminal", TERMINAL)
@pytest.mark.parametrize("target", ["created", "projecting", "running",
                                    "submitted", "reviewing", "suspended"])
def test_terminal_run_never_moves_to_active(conn, terminal, target):
    """任何活跃目标态都不能从终态写入。"""
    conn.execute(
        "INSERT INTO runs (id, role_slug, status, started_at) VALUES (?,?,?,?)",
        ("R1", "dev", terminal, "2026-01-01T00:00:00+00:00"))
    conn.commit()
    from anvil import run_status
    ok = runs_service.set_status(
        conn, "R1", target, from_statuses=run_status.ACTIVE_RUN_STATUSES)
    assert ok is False
    assert runs_service.get_run(conn, "R1")["status"] == terminal
