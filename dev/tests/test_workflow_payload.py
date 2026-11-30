"""T23：响应载荷按 definition schema 版本分流。

v1/缺失：保持既有宽容规范化（dict→字符串、未知状态兜底）；
v2：不重写形状，不把 dict 压成字符串，也不改写未知状态。
"""
from __future__ import annotations

from anvil.workflow_payload import normalize_workflow_payload

CREATED = "2026-11-24T00:00:00+00:00"


def _workflow(definition: dict, *, status: str = "running",
              column_version: int | None = None) -> dict:
    payload = {
        "id": "W-1",
        "task_id": "T-1",
        "status": status,
        "created_at": CREATED,
        "updated_at": CREATED,
        "definition": definition,
        "steps": [{
            "workflow_id": "W-1",
            "step_id": "S1",
            "title": "步骤",
            "status": "pending",
            "updated_at": CREATED,
            "acceptance": [{"text": "测试通过"}],
            "decision_authority": "both",
        }],
    }
    if column_version is not None:
        payload["definition_schema_version"] = column_version
    return payload


def test_v1_payload_is_legacy_normalized():
    """缺省版本沿用现有行为：对象压成字符串、未知状态兜底为 terminated。"""
    out = normalize_workflow_payload(_workflow(
        {"feedback_rules": [{"when": "条件", "action": "动作"}]},
        status="paused",
    ))
    assert out["status"] == "terminated"
    assert out["definition"]["feedback_rules"] == ["条件：动作"]
    assert out["steps"][0]["acceptance"] == ["测试通过"]
    assert out["steps"][0]["decision_authority"] == ""


def test_v2_definition_is_not_rewritten_by_version_marker():
    """definition.schema_version=2 时，形状与状态原样透传。"""
    out = normalize_workflow_payload(_workflow(
        {"schema_version": 2,
         "feedback_rules": [{"when": "条件", "action": "动作"}]},
        status="paused",
    ))
    assert out["status"] == "paused"
    assert out["definition"]["feedback_rules"] == [{"when": "条件", "action": "动作"}]
    assert out["steps"][0]["acceptance"] == [{"text": "测试通过"}]
    assert out["steps"][0]["decision_authority"] == "both"


def test_v2_detected_from_persisted_column():
    """读模型带 definition_schema_version 列时同样按 v2 处理。"""
    out = normalize_workflow_payload(_workflow(
        {"feedback_rules": [{"when": "条件", "action": "动作"}]},
        status="paused",
        column_version=2,
    ))
    assert out["status"] == "paused"
    assert out["definition"]["feedback_rules"] == [{"when": "条件", "action": "动作"}]


def test_historical_failed_status_is_aliased_to_terminated():
    """`failed` 不是 workflow 的真实状态；历史行读取时必须别名到 terminated。

    无论 definition 版本，公开 schema 已不含 failed，原样透传会让响应校验 500。
    """
    for definition in ({}, {"schema_version": 2}):
        out = normalize_workflow_payload(_workflow(definition, status="failed"))
        assert out["status"] == "terminated", definition


def test_public_workflow_status_excludes_failed():
    """公开 schema 的 workflow 状态只保留真实写入值。"""
    from typing import get_args

    from anvil.schemas import WorkflowOut

    statuses = set(get_args(WorkflowOut.model_fields["status"].annotation))
    assert statuses == {"running", "done", "terminated"}


def test_connect_prechecks_legacy_failed_workflows(tmp_path, caplog):
    """启动预检发现历史 failed 行并告警；读取别名仍由 payload 层兜底。"""
    from anvil.db import connect, count_legacy_failed_workflows

    db = tmp_path / "legacy-failed.db"
    conn = connect(str(db))
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W-F','T-1','{}','failed',?,?)",
        (CREATED, CREATED))
    conn.commit()
    assert count_legacy_failed_workflows(conn) == 1
    conn.close()

    with caplog.at_level("WARNING", logger="anvil.db"):
        conn = connect(str(db))
    conn.close()
    assert any("failed" in record.message for record in caplog.records)
