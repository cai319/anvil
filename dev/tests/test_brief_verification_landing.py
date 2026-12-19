"""D11 验收落点检查：brief_refs 展开、验证节点识别与任务级验收落点。

覆盖 spec #276 / ticket #278：

- 只写 ``brief_refs`` 序号 → 服务端展开成验收原文并写回草案；
- 索引越界 / 简报缺失 → 拒绝，不静默跳过；
- 只落到实现节点、文本歧义、文本候选角色与依赖角色相同 → 拒绝；
- ``kind=decision``、``gate+reviewer``、旧顶层 loop 的 verify/verify2/decide
  被结构识别；
- 任务级验收只落 loop 级或 loop body → 拒绝；落静态最终 decision → 通过；
- ``deferred`` 只接受具体范围理由；flat/light 补 human decision / gate+reviewer；
- human acknowledge 可绕过，但 ledger 记录检查名与未覆盖验收；
- workflow_revision 在 patch 合并后的完整树上检查。
"""
from __future__ import annotations

import json

import pytest

from anvil.db import connect
from anvil.services import board
from anvil.services import roles
from anvil.services import workflow as wf_service
from anvil.util import ConflictError, now_iso

from tests.conftest import seed_task_row as _task


def _brief(conn, acceptance, *, tid: str = "T1", plan_shape: str = "auto") -> None:
    brief = {
        "goal": "g",
        "true_intent": "t",
        "acceptance": list(acceptance),
        "non_goals": [],
        "weight": "standard",
        "plan_shape": plan_shape,
    }
    conn.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(brief), tid))
    conn.commit()


def _draft(conn, tree, *, created_by: str = "human", tid: str = "T1"):
    return board.create_draft(
        conn, goal="g", tree=tree, created_by=created_by,
        source_task=tid, kind="workflow")


def _fresh(tree):
    return json.loads(json.dumps(tree))


def _steps_by_id(tree):
    return {s["id"]: s for s in tree["steps"]}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "landing.db"))
    _task(c)
    for slug in ("dev", "qa", "lead", "auditor"):
        roles.create(c, slug=slug, display_name=slug, definition={})
    return c


# ---- 服务端 brief_refs 展开 -------------------------------------------------


def test_index_only_refs_expand_into_acceptance_and_persist(conn):
    _brief(conn, ["登录成功返回 token"])
    tree = {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现登录"]},
            {"id": "S2", "title": "独立验证", "role": "qa",
             "verifier_role": "auditor", "depends_on": ["S1"],
             "brief_refs": ["1"]},
        ],
    }
    draft = _draft(conn, tree)
    stored = _steps_by_id(draft["tree"])
    assert "登录成功返回 token" in stored["S2"]["acceptance"]
    # 写回草案并落库；不是只在内存里展开。
    row = conn.execute(
        "SELECT tree_json FROM board_drafts WHERE id=?", (draft["id"],)).fetchone()
    persisted = _steps_by_id(json.loads(row["tree_json"]))
    assert "登录成功返回 token" in persisted["S2"]["acceptance"]


def test_expansion_is_deduplicated(conn):
    _brief(conn, ["登录可用"])
    tree = {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现登录"]},
            {"id": "S2", "title": "独立验证", "role": "qa",
             "verifier_role": "auditor", "depends_on": ["S1"],
             "acceptance": ["登录可用"], "brief_refs": ["1"]},
        ],
    }
    draft = _draft(conn, tree)
    acceptance = _steps_by_id(draft["tree"])["S2"]["acceptance"]
    assert acceptance.count("登录可用") == 1


def test_out_of_range_index_rejects(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [
                {"id": "S1", "title": "实现登录", "role": "dev"},
                {"id": "S2", "title": "独立验证", "role": "qa",
                 "depends_on": ["S1"], "brief_refs": ["9"]},
            ],
        })
    assert "out of range" in str(exc.value)


def test_refs_without_confirmed_brief_reject(conn):
    _task(conn, "T2")
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [
                {"id": "S1", "title": "实现登录", "role": "dev"},
                {"id": "S2", "title": "独立验证", "role": "qa",
                 "depends_on": ["S1"], "brief_refs": ["1"]},
            ],
        }, tid="T2")
    assert "confirmed brief" in str(exc.value)


# ---- 验证节点识别 -----------------------------------------------------------


def test_implement_only_landing_rejected(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [{
                "id": "S1", "title": "实现登录", "role": "dev",
                "brief_refs": ["1"],
            }],
        })
    message = str(exc.value)
    assert "登录可用" in message
    assert "verification" in message or "verify" in message


def test_ambiguous_text_candidate_rejected(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [
                {"id": "S1", "title": "实现登录", "role": "dev",
                 "acceptance": ["实现登录"]},
                {"id": "S2", "title": "Implement checkout", "role": "qa",
                 "depends_on": ["S1"], "brief_refs": ["1"]},
            ],
        })
    message = str(exc.value)
    assert "ambiguous" in message.lower()
    assert "Implement checkout" in message


def test_text_candidate_same_role_as_dependency_rejected(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [
                {"id": "S1", "title": "实现登录", "role": "dev",
                 "acceptance": ["实现登录"]},
                {"id": "S2", "title": "独立验证", "role": "dev",
                 "depends_on": ["S1"], "brief_refs": ["1"]},
            ],
        })
    assert "role" in str(exc.value).lower()


def test_decision_kind_is_structural(conn):
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现登录"]},
            {"id": "D1", "title": "最终裁决", "role": "lead", "kind": "decision",
             "verifier_role": "qa", "depends_on": ["S1"],
             "on_reject": ["S1"], "brief_refs": ["1"]},
        ],
    })
    assert draft["status"] == "pending"
    assert "登录可用" in _steps_by_id(draft["tree"])["D1"]["acceptance"]


def test_gate_with_reviewer_is_structural(conn):
    _brief(conn, ["登录可用"])
    roles.create(conn, slug="reviewer", display_name="Reviewer", definition={})
    draft = _draft(conn, {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现登录"]},
            {"id": "G1", "title": "验收门", "role": "dev", "gate": True,
             "reviewer": "reviewer", "depends_on": ["S1"],
             "brief_refs": ["1"]},
        ],
    })
    assert draft["status"] == "pending"


def test_legacy_top_level_loop_verify_phase_is_structural(conn):
    _brief(conn, ["执行产出可复核"], plan_shape="slices")
    draft = _draft(conn, {
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "lead",
             "kind": "plan_slices"},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "auditor"},
            "verify": {"role": "reviewer", "brief_refs": ["1"]},
            "fix": {"role": "developer"},
            "verify2": {"role": "reviewer"},
            "decide": {"role": "lead"},
        },
    })
    assert draft["status"] == "pending"


# ---- 任务级验收落点 ---------------------------------------------------------


def test_task_acceptance_on_loop_body_rejected(conn):
    _brief(conn, ["登录可用"], plan_shape="loop")
    for slug in ("developer", "tester", "pm"):
        roles.create(conn, slug=slug, display_name=slug, definition={})
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [{
                "id": "deliver", "title": "交付", "role": "developer",
                "loop": {
                    "cycles": ["c1"],
                    "body": [
                        {"id": "implement", "title": "实现",
                         "role": "developer", "acceptance": ["实现完成"]},
                        {"id": "verify", "title": "验证", "role": "tester",
                         "depends_on": ["implement"], "brief_refs": ["1"]},
                        {"id": "decide", "title": "决策", "role": "pm",
                         "kind": "decision", "depends_on": ["verify"],
                         "on_reject": ["implement"]},
                    ],
                },
            }],
        })
    message = str(exc.value)
    assert "登录可用" in message
    assert "loop" in message.lower()


def test_task_acceptance_on_final_static_decision_passes(conn):
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现登录"]},
            {"id": "D1", "title": "最终裁决", "role": "lead", "kind": "decision",
             "verifier_role": "qa", "depends_on": ["S1"],
             "on_reject": ["S1"], "brief_refs": ["1"]},
        ],
    })
    assert draft["status"] == "pending"


# ---- deferred 语义 ----------------------------------------------------------


def test_deferred_with_specific_scope_reason_passes(conn):
    _brief(conn, ["支付可用"])
    draft = _draft(conn, {
        "steps": [{"id": "S1", "title": "实现登录", "role": "dev",
                   "verifier_role": "qa", "acceptance": ["别的验收"]}],
        "deferred": [{
            "acceptance": "支付可用",
            "reason": "支付模块属于下一期交付，本任务范围不包含",
        }],
    })
    assert draft["status"] == "pending"


def test_deferred_boilerplate_final_review_rejected(conn):
    _brief(conn, ["支付可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [{"id": "S1", "title": "实现登录", "role": "dev",
                       "acceptance": ["别的验收"]}],
            "deferred": [{
                "acceptance": "支付可用",
                "reason": "由最终人工评审承担",
            }],
        })
    assert "deferred" in str(exc.value).lower()


# ---- flat/light 与绕过审计 --------------------------------------------------


def test_flat_without_verification_gets_actionable_error(conn):
    _brief(conn, ["登录可用"])
    with pytest.raises(ConflictError) as exc:
        _draft(conn, {
            "steps": [{"id": "S1", "title": "实现登录", "role": "dev",
                       "brief_refs": ["1"]}],
        })
    message = str(exc.value)
    assert "decision" in message
    assert "reviewer" in message


def test_human_acknowledgement_bypasses_and_ledgers(conn):
    _brief(conn, ["登录可用"])
    draft = _draft(conn, {
        "brief_coverage_acknowledged": True,
        "steps": [{"id": "S1", "title": "实现登录", "role": "dev",
                   "acceptance": ["别的验收"]}],
    })
    assert draft["status"] == "pending"
    row = conn.execute(
        "SELECT payload_json FROM events WHERE event_type=? AND task_id=? "
        "ORDER BY id DESC LIMIT 1",
        ("brief.verification_bypassed", "T1")).fetchone()
    assert row is not None
    payload = json.loads(row["payload_json"])
    assert payload.get("check") == "brief.verification"
    assert any("登录可用" in item for item in payload.get("uncovered") or [])


# ---- 确定性差异与 revision 完整树 -------------------------------------------


def test_same_draft_against_two_briefs_differs(conn):
    _task(conn, "T2")
    _brief(conn, ["登录可用"], tid="T1")
    _brief(conn, ["登录可用", "导出报告"], tid="T2")
    tree = {
        "steps": [
            {"id": "S1", "title": "实现登录", "role": "dev",
             "acceptance": ["实现登录"]},
            {"id": "S2", "title": "独立验证", "role": "qa",
             "verifier_role": "auditor", "depends_on": ["S1"],
             "brief_refs": ["1"]},
        ],
    }
    board.validate_draft(
        conn, kind="workflow", tree=_fresh(tree), created_by="human",
        source_task="T1")
    with pytest.raises(ConflictError) as exc:
        board.validate_draft(
            conn, kind="workflow", tree=_fresh(tree), created_by="human",
            source_task="T2")
    assert "导出报告" in str(exc.value)


REVISION_BRIEF = {
    "goal": "认证",
    "true_intent": "t",
    "acceptance": ["认证可用"],
    "non_goals": [],
}


def _revision_env(tmp_path, *, static_acceptance):
    conn = connect(str(tmp_path / "revision-landing.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,clarification_status,intent_brief_json,"
        "created_at,updated_at) VALUES ('T-REV','rev','in_progress','confirmed',?,?,?)",
        (json.dumps(REVISION_BRIEF), now, now))
    conn.commit()
    definition = {
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "lead",
             "kind": "plan_slices"},
            {"id": "F1", "title": "最终裁决", "role": "lead", "kind": "decision",
             "verifier_role": "qa", "depends_on": ["P1"], "on_reject": ["P1"],
             "acceptance": list(static_acceptance)},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "auditor", "title": "执行"},
            "verify": {"role": "reviewer", "title": "验证"},
            "fix": {"role": "developer", "title": "修复"},
            "verify2": {"role": "reviewer", "title": "复验"},
            "decide": {"role": "lead", "title": "决策"},
        },
    }
    roles.create(conn, slug="qa", display_name="qa", definition={})
    wf = wf_service.create_workflow(conn, "T-REV", definition)
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", {"slices": [
        {"id": "auth", "title": "认证", "brief_refs": ["认证可用"]},
    ]})
    return conn, wf["id"]


def _completed_revision_env(tmp_path):
    """静态 F0 已完成并覆盖简报；F1 仍 pending，可安全修订。"""
    conn = connect(str(tmp_path / "revision-completed.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,clarification_status,intent_brief_json,"
        "created_at,updated_at) VALUES ('T-REV-C','rev','in_progress','confirmed',?,?,?)",
        (json.dumps(REVISION_BRIEF), now, now))
    conn.commit()
    definition = {
        "steps": [
            {"id": "P1", "title": "切片计划", "role": "lead",
             "kind": "plan_slices"},
            {"id": "F0", "title": "最终裁决", "role": "lead", "kind": "decision",
             "verifier_role": "qa", "depends_on": ["P1"], "on_reject": ["P1"],
             "acceptance": ["认证可用"]},
            {"id": "F1", "title": "补充裁决", "role": "lead", "kind": "decision",
             "depends_on": ["F0"], "on_reject": ["F0"]},
        ],
        "loop": {
            "from": "P1",
            "execute": {"role": "auditor", "title": "执行"},
            "verify": {"role": "reviewer", "title": "验证"},
            "fix": {"role": "developer", "title": "修复"},
            "verify2": {"role": "reviewer", "title": "复验"},
            "decide": {"role": "lead", "title": "决策"},
        },
    }
    roles.create(conn, slug="qa", display_name="qa", definition={})
    wf = wf_service.create_workflow(conn, "T-REV-C", definition)
    wf_service.advance(conn, wf["id"], starter=lambda *a: {"id": "r1"})
    wf_service.apply_slice_plan(conn, wf["id"], "P1", "lead", {"slices": [
        {"id": "auth", "title": "认证", "brief_refs": ["认证可用"]},
    ]})
    conn.execute(
        "UPDATE workflow_steps SET status='approved' "
        "WHERE workflow_id=? AND step_id='F0'", (wf["id"],))
    conn.commit()
    return conn, wf["id"]


def test_revision_keeps_coverage_from_completed_static_step(tmp_path):
    conn, wid = _completed_revision_env(tmp_path)
    try:
        impact = wf_service.preview_revision(conn, wid, {
            "patch_steps": [{
                "step_id": "F1", "fields": {"instructions": "补充说明"}}],
        })
        assert impact["safe"] is True, impact
    finally:
        conn.close()


def test_revision_checks_merged_tree_and_rejects_missing_static_coverage(tmp_path):
    conn, wid = _revision_env(tmp_path, static_acceptance=["认证可用"])
    try:
        # 保持静态 decision 的验收时修订通过。
        impact = wf_service.preview_revision(conn, wid, {
            "patch_steps": [{
                "step_id": "F1", "fields": {"acceptance": ["认证可用"]}}],
        })
        assert impact["safe"] is True, impact
        # 删除静态最终 decision 的验收后，即使切片仍按 refs 覆盖，
        # D11 也在 patch 合并后的完整树上拒绝。
        impact = wf_service.preview_revision(conn, wid, {
            "patch_steps": [{
                "step_id": "F1", "fields": {"acceptance": []}}],
        })
        assert impact["safe"] is False
        assert impact["classification"] == "invalid"
        assert "认证可用" in impact["summary"]
    finally:
        conn.close()
