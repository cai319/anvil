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
    """缺省版本沿用现有行为：对象压成字符串、未知状态兜底为 failed。"""
    out = normalize_workflow_payload(_workflow(
        {"feedback_rules": [{"when": "条件", "action": "动作"}]},
        status="paused",
    ))
    assert out["status"] == "failed"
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
