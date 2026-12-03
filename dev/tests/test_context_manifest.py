"""Context manifest：CIC 记录了哪些来源，且任务 B 不含任务 A 的 task-scoped 来源。"""
from __future__ import annotations

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_manifest, memory
from anvil.services.daemon import DaemonManager
from anvil.util import now_iso


@pytest.fixture
def conn(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    c = connect(str(tmp_path / "t.db"))
    now = now_iso()
    for tid, title in (("TA", "Auth JWT audit"), ("TB", "Admin JWT console")):
        c.execute(
            "INSERT INTO tasks (id,title,status,tags_json,repo,created_at,updated_at) "
            "VALUES (?,?,'in_progress','[\"jwt\"]','openssl',?,?)",
            (tid, title, now, now))
    c.commit()
    memory.write_note(
        c, "dev", "knowledge/TA/snapshot.md", "TASNAPSHOTUNIQUE jwt strict",
        kind="task_snapshot", scope="task", task_id="TA")
    memory.write_note(
        c, "dev", "vulns/jwt.md", "ROLEPATTERNUNIQUE jwt algorithm confusion",
        kind="vulnerability_pattern", scope="role", tags=["jwt"], repo="openssl")
    yield c
    c.close()


def test_cic_manifest_records_sources_without_cross_task_leak(conn, tmp_path):
    mgr = DaemonManager(str(tmp_path / "t.db"), enabled=False)
    text_a = mgr._build_cic(conn, "dev", "TA", run_id="rA")
    text_b = mgr._build_cic(conn, "dev", "TB", run_id="rB")
    assert "TASNAPSHOTUNIQUE" in text_a
    assert "TASNAPSHOTUNIQUE" not in text_b

    a = context_manifest.list_for_run(conn, "rA")[0]
    b = context_manifest.list_for_run(conn, "rB")[0]
    assert a["kind"] == "cic" and a["task_id"] == "TA"
    assert b["kind"] == "cic" and b["task_id"] == "TB"
    assert a["total_chars"] > 0 and b["total_chars"] > 0
    assert any("TA" in (blk.get("source_ids") or []) for blk in a["blocks"])
    assert all("TA" not in (blk.get("source_ids") or []) for blk in b["blocks"])
    # 角色级知识可以跨任务出现，但 manifest 必须标注 scope=role。
    assert any(blk.get("scope") in ("role", "role_or_task") for blk in b["blocks"])
    # v1.8x #231: the delivered manifest is explicitly versioned.
    assert a["manifest_schema_version"] == 2
    assert b["manifest_schema_version"] == 2


def test_context_manifest_accepts_integer_source_ids():
    """回归：CIC 块的 source_ids 可能是活动 id（整数），响应契约必须接受。"""
    from anvil.schemas import ContextManifestOut

    manifest = ContextManifestOut.model_validate({
        "id": 1,
        "run_id": "R1",
        "role_slug": "dev",
        "task_id": "T1",
        "slice_key": None,
        "kind": "cic",
        "budget_chars": 32000,
        "total_chars": 10,
        "blocks": [{
            "name": "recent_messages", "kind": "messages", "chars": 10,
            "source_ids": [10484, "knowledge-1"],
        }],
        "omitted": [],
        "created_at": "2026-11-22T00:00:00+00:00",
    })
    assert manifest.blocks[0].source_ids == [10484, "knowledge-1"]


# ---- v1.8x #231 manifest / explain contract -------------------------------

def test_manifest_document_declares_version_and_coordinates():
    import json
    from pathlib import Path

    from anvil.services import context_packet as cp

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "contracts"
         / "context_manifest_schema.json").read_text(encoding="utf-8"))
    assert schema["schema_version"] == cp.MANIFEST_SCHEMA_VERSION == 2

    address = cp.ContextAddress(
        address_type=cp.ADDRESS_FLAT_SLICE, task_id="T1", workflow_id="W1",
        slice_id="S1", run_id="R1", attempt_id="R1", role_slug="dev")
    packet = cp.ContextPacket(
        address=address, role_slug="dev", text="body", blocks=(),
        budget_chars=100, requested_session_mode="resume",
        actual_session_mode="fresh", recovery_point_verified=False,
        candidate_version="git:abc123")
    doc = packet.manifest()

    assert doc["schema_version"] == cp.MANIFEST_SCHEMA_VERSION
    for key in schema["required"]:
        assert key in doc, key
    for coord in schema["properties"]["coordinates"]["required"]:
        assert coord in doc["coordinates"], coord
    assert doc["coordinates"]["slice_id"] == "S1"
    assert doc["coordinates"]["attempt_id"] == "R1"
    assert doc["coordinates"]["address_type"] == cp.ADDRESS_FLAT_SLICE
    assert doc["session"]["requested_mode"] == "resume"


def test_explain_manifest_normalizes_stored_rows():
    import json
    from pathlib import Path

    from anvil.services import context_packet as cp

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "contracts"
         / "context_manifest_schema.json").read_text(encoding="utf-8"))
    row = {
        "run_id": "R1", "role_slug": "dev", "task_id": "T1",
        "workflow_id": "W1", "slice_id": "S1", "attempt_id": "R1",
        "cycle_id": None, "loop_item_id": None, "logical_step_id": "LS",
        "stage": "work", "address_type": cp.ADDRESS_FLAT_SLICE,
        "context_packet": {}, "blocks": [], "omitted": [],
        "budget_chars": 100, "total_chars": 10, "overrun_chars": 0,
        "delivery_status": "delivered", "missing_required": [],
        "candidate_version_id": "git:abc123",
    }
    doc = cp.explain_manifest(row)
    assert doc["schema_version"] == 2
    for key in schema["required"]:
        assert key in doc, key
    assert doc["coordinates"]["task_id"] == "T1"
    assert doc["coordinates"]["slice_id"] == "S1"
    assert doc["coordinates"]["attempt_id"] == "R1"
    assert doc["candidate_version"] == "git:abc123"
