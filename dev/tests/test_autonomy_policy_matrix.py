"""#479 acceptance matrix: autonomy defaults, L1 protection, prompts and docs.

Cross-cuts the interrupt-necessity policy, CLI help and tracked docs so the
HITL boundary cannot drift back to "every --need-reply is a human todo".
"""
from __future__ import annotations

from pathlib import Path

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import interrupt_policy as ip
from anvil.util import now_iso

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "matrix.db"))
    yield c
    c.close()


def _seed(conn, *, recovery_count: int = 0, planner: str | None = "pm") -> None:
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id, title, status, planner, created_at, updated_at) "
        "VALUES ('T1','t','in_progress',?,?,?)",
        (planner, now, now))
    conn.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
        "VALUES ('T1','dev',?)", (now,))
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, recovery_count) "
        "VALUES ('R1','dev','T1','running',?)", (recovery_count,))
    conn.commit()


def _request(**kw):
    return ip.InterruptRequest(
        task_id="T1", producer="test",
        kind=kw.pop("kind", ip.InterruptKind.MENTION),
        requested_strength=kw.pop("strength", ip.InterruptStrength.ASK),
        actor_role=kw.pop("actor_role", "dev"),
        **kw,
    )


MATRIX = [
    # id, seed patch, request patch, expected disposition, expected reason
    ("l2_no_gating_no_candidates", {"planner": None}, {},
     ip.InterruptDisposition.NOTIFY, "no_escalation_required"),
    ("l2_local_retry_available", {}, {"run_id": "R1",
                                      "recovery_candidates": (
                                          ip.RecoveryAction.RETRY,)},
     ip.InterruptDisposition.LOCAL_RECOVERY,
     "local_recovery_available"),
    ("l2_peer_negotiation", {}, {"recovery_candidates": (
        ip.RecoveryAction.NEGOTIATE,)},
     ip.InterruptDisposition.PEER_NEGOTIATION, "peer_negotiation_available"),
    ("l2_retry_exhausted_notifies",
     {"recovery_count": config.RUN_AUTO_RECOVER_MAX_ATTEMPTS},
     {"kind": ip.InterruptKind.MENTION, "run_id": "R1",
      "recovery_candidates": (ip.RecoveryAction.RETRY,)},
     ip.InterruptDisposition.NOTIFY, "recovery_exhausted"),
    ("l2_gating_irreversible", {},
     {"hints": {"irreversible": True}},
     ip.InterruptDisposition.ASK, "irreversible_action"),
    ("l2_gating_decide", {},
     {"strength": ip.InterruptStrength.DECIDE,
      "hints": {"risk_level": "critical"}},
     ip.InterruptDisposition.DECIDE, "high_risk"),
    ("replan_exhausted_still_asks",
     {"recovery_count": config.RUN_AUTO_RECOVER_MAX_ATTEMPTS},
     {"kind": ip.InterruptKind.REPLAN, "run_id": "R1",
      "recovery_candidates": (ip.RecoveryAction.RETRY,)},
     ip.InterruptDisposition.ASK, "recovery_exhausted"),
]


@pytest.mark.parametrize(
    "case,seed_patch,request_patch,expected,reason",
    MATRIX, ids=[row[0] for row in MATRIX])
def test_autonomy_policy_matrix(conn, case, seed_patch, request_patch,
                                expected, reason):
    seed = {"planner": "pm", **seed_patch}
    _seed(conn, **seed)
    decision = ip.evaluate_interrupt(conn, _request(**request_patch))
    assert decision.disposition is expected, (case, decision)
    assert decision.reason == reason
    if expected is ip.InterruptDisposition.PEER_NEGOTIATION:
        assert decision.peer_role == "pm"
    if expected is ip.InterruptDisposition.NOTIFY:
        assert decision.recovery is None


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_cli_help_and_docs_align_decision_and_need_reply_semantics():
    cli_ref = _read("docs/cli-reference.md")
    compat = _read("docs/compatibility-v1.8x.md")
    troubleshooting = _read("docs/troubleshooting.md")
    readme = _read("README.md")
    cli_source = _read("dev/agentcli/anvil_cli/task_cmds.py")
    epilogs = _read("dev/agentcli/anvil_cli/epilogs.py")

    assert "显式 `--decision`/`--need-reply` 是收件箱决策条目" not in cli_ref
    assert "真实 gating" in cli_ref
    assert "永不降级" in cli_ref
    assert "不生成阻塞待办" in cli_ref
    assert "角色协商" in cli_ref
    assert "仅 **workflow slice run 中的执行" in cli_ref
    assert "非 gating" in compat
    assert "不生成阻塞待办" in troubleshooting
    assert "L1 human-only" in readme or "L1 门禁" in readme
    # CLI help keeps the formal gate / autonomy boundary explicit.
    assert "永不降级" in cli_source
    assert "非 gating" in cli_source
    assert "角色协商" in epilogs
    assert "永不降级" in epilogs
