"""ContextDelivery facade: canonical Context Packet is the only path (#482).

Public seams under test:
- ``ContextDelivery.build(conn, request)`` returns rendered text, one manifest
  result and a handoff acknowledgement;
- every cold/warm delivery is built through ``context_packet`` by address;
  there is no legacy CIC / assembler fallback;
- missing required input, forbidden blocks and illegal/cross-workflow
  addresses fail closed with an actionable error + blocked manifest/audit row;
- pending handoff is injected exactly once and recorded as a manifest block;
- the manifest records delivered/omitted blocks, trims, session mode,
  recovery location and any downgrade reason.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import (
    context_delivery, context_manifest, context_packet,
)
from anvil.services import roles as roles_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.services.context_engine import ContextEngineMixin
from anvil.util import now_iso

pytest.importorskip("anvil.graph")


BRIEF = {
    "goal": "让审计员能快速定位 JWT 算法缺陷",
    "true_intent": "降低误报并给出可复现 PoC",
    "acceptance": ["覆盖 alg=none", "给出复现脚本"],
    "constraints": ["只读，不改生产代码"],
    "plan_shape": "loop",
    "weight": "standard",
}

HANDOFF = "## 你离开任务期间的新进展\n- [human] HANDOFFUNIQUE 进展\n\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "CONTEXT_ASSEMBLER_V2", True)
    monkeypatch.setattr(config, "WARM_DELTA_GENERIC", True)
    monkeypatch.setattr(config, "CONTEXT_PACKET_DEDUPE", True)
    monkeypatch.setattr(config, "CONTEXT_MANIFEST_ENABLED", True)
    c = connect(str(tmp_path / "delivery.db"))
    roles_service.create(c, slug="developer", display_name="Developer", definition={
        "runtime": {"id": "claude-code"},
        "capabilities": {"python": 0.9},
        "responsibilities": ["实现"],
        "concurrency": {"max_parallel": 2},
        "workspace": {"repos": ["repo-a"]},
    })
    task = tasks_service.create(
        c, title="Context Delivery", description="检查上下文投递",
        repo="openssl", tags=["jwt"], acceptance=["覆盖 alg=none"],
        assignees=["developer"])
    c.execute(
        "UPDATE tasks SET clarification_status='confirmed', intent_brief_json=? "
        "WHERE id=?", (json.dumps(BRIEF, ensure_ascii=False), task["id"]))
    c.commit()
    yield c, task["id"]
    c.close()


def _make_run(conn, task_id, *, run_id="R1", stage="planning",
              workflow_id=None, step_id=None, native_session_id=None,
              prompt="RUNPROMPT") -> str:
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, workflow_id, step_id,"
        " stage, prompt, native_session_id, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (run_id, "developer", task_id, "running", workflow_id, step_id,
         stage, prompt, native_session_id, now_iso()))
    conn.commit()
    return run_id


def _flat_workflow(conn, task_id):
    return wf_service.create_workflow(conn, task_id, {
        "steps": [{"id": "S1", "title": "flat slice", "role": "developer",
                   "acceptance": ["flat ok"]}],
    })


def _manifest_rows(conn):
    return conn.execute(
        "SELECT * FROM context_manifests ORDER BY id").fetchall()


def _request(**overrides):
    base = dict(role="developer")
    base.update(overrides)
    return context_delivery.ContextDeliveryRequest(**base)


def _delivery():
    return context_delivery.ContextDelivery()


# ---- canonical cold path --------------------------------------------------


def test_cold_slice_path_matches_build_context_packet_and_writes_one_manifest(
        env):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-PKT", stage="work",
        workflow_id=wf["id"], step_id="S1")
    expected = context_packet.build_context_packet(
        conn, run_id=run_id, task_id=task_id, role_slug="developer",
        slice_id="S1", stage=None, warm=False,
        wake_note="WAKENOTE packet",
        requested_session_mode="fresh", actual_session_mode="fresh").render()

    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=True,
        wake_note="WAKENOTE packet"))

    assert result.path == "context_packet"
    assert result.rendered_text == expected
    assert "flat slice" in result.rendered_text
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "context_packet"
    assert rows[0]["delivery_status"] == "delivered"
    assert result.manifest.id == rows[0]["id"]


def test_cold_handoff_is_injected_once_and_recorded_as_manifest_block(env):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-CANON-COLD", stage="work",
        workflow_id=wf["id"], step_id="S1")
    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=True,
        handoff=HANDOFF, handoff_selected_ids=(3,),
        task_prefix="PREFIX-SHOULD-NOT-APPEAR\n", body="BODY-SHOULD-NOT-APPEAR"))

    assert result.path == "context_packet"
    assert result.replaces_body is True
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert "BODY-SHOULD-NOT-APPEAR" not in result.rendered_text
    assert result.handoff.injected is True
    assert result.handoff.pending is True
    assert result.handoff.selected_ids == (3,)
    rows = _manifest_rows(conn)
    assert [r["kind"] for r in rows] == ["context_packet"]
    blocks = json.loads(rows[0]["blocks_json"])
    assert any(b["name"] == "handoff" for b in blocks)


def test_planning_uses_canonical_packet_without_legacy(env):
    conn, task_id = env
    run_id = _make_run(
        conn, task_id, run_id="R-CANON-PLAN", stage="planning",
        prompt="[anvil:plan]\nEXTRA-CONSTRAINT-UNIQUE")
    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, cic_pending=True))

    assert result.path == "context_packet"
    assert result.fallback_from is None
    assert "EXTRA-CONSTRAINT-UNIQUE" in result.rendered_text
    assert BRIEF["goal"] in result.rendered_text
    rows = _manifest_rows(conn)
    assert [r["kind"] for r in rows] == ["context_packet"]
    payload = json.loads(rows[0]["context_packet_json"])
    assert payload["address_type"] == context_packet.ADDRESS_TASK_CLARIFY


def test_legacy_flags_do_not_change_the_canonical_path(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", False)
    monkeypatch.setattr(config, "CONTEXT_ASSEMBLER_V2", False)
    run_id = _make_run(conn, task_id, run_id="R-PLAN", stage="planning")
    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, cic_pending=True))
    assert result.path == "context_packet"
    assert _manifest_rows(conn)[0]["kind"] == "context_packet"


# ---- canonical warm path --------------------------------------------------


def test_warm_slice_path_injects_handoff_once(env):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-PKT-WARM", stage="work",
        workflow_id=wf["id"], step_id="S1",
        native_session_id="sess-warm")
    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=False,
        wake_note="WAKENOTE warm", handoff=HANDOFF,
        handoff_selected_ids=(21,)))

    assert result.path == "context_packet"
    assert result.warm is True
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert "HANDOFFUNIQUE" in result.rendered_text
    assert "WAKENOTE warm" in result.rendered_text
    assert result.handoff.injected is True
    assert result.handoff.selected_ids == (21,)
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "context_packet"


@pytest.mark.parametrize("generic_enabled", [True, False])
def test_warm_generic_task_is_delta_only_under_both_flags(
        env, monkeypatch, generic_enabled):
    conn, task_id = env
    monkeypatch.setattr(config, "WARM_DELTA_GENERIC", generic_enabled)
    run_id = _make_run(
        conn, task_id, run_id="R-TASK-WARM", stage="task",
        native_session_id="sess-warm",
        prompt="GENERICTASK 完整任务说明与协议")
    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, cic_pending=False,
        wake_note="WAKENOTE task", body="FULLPROMPT"))

    assert result.path == "context_packet"
    assert result.warm is True
    assert "WAKENOTE task" in result.rendered_text
    assert "FULLPROMPT" not in result.rendered_text
    assert "GENERICTASK 完整任务说明与协议" not in result.rendered_text
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "context_packet"


def test_warm_manifest_records_session_and_recovery(env):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-WARM-META", stage="work",
        workflow_id=wf["id"], step_id="S1",
        native_session_id="sess-recovery-1")
    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=False))

    assert result.path == "context_packet"
    row = _manifest_rows(conn)[0]
    assert row["requested_session_mode"] == "resume"
    assert row["actual_session_mode"] == "resume"
    assert row["recovery_point_verified"] == 1
    assert row["recovery_location"] == "sess-recovery-1"
    payload = json.loads(row["context_packet_json"])
    assert payload["degrade_reason"] is None
    assert payload["session"]["requested_mode"] == "resume"
    assert payload["session"]["actual_mode"] == "resume"
    assert payload["session"]["recovery_point_verified"] is True
    assert payload["session"]["recovery_location"] == "sess-recovery-1"


def test_warm_without_native_session_records_degrade_reason(env):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-WARM-DEGRADE", stage="work",
        workflow_id=wf["id"], step_id="S1")
    _delivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=False))

    row = _manifest_rows(conn)[0]
    assert row["requested_session_mode"] == "resume"
    assert row["actual_session_mode"] == "fresh"
    assert row["recovery_point_verified"] == 0
    payload = json.loads(row["context_packet_json"])
    assert "session_mode_downgraded" in payload["degrade_reason"]
    assert payload["session"]["reason"] == payload["degrade_reason"]


def test_warm_packet_failure_does_not_fall_back(env, monkeypatch):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-PKT-FAIL", stage="work",
        workflow_id=wf["id"], step_id="S1",
        native_session_id="sess-warm")

    def _boom(*args, **kwargs):
        raise RuntimeError("packet build failed")

    monkeypatch.setattr(context_packet, "build_context_packet", _boom)
    with pytest.raises(RuntimeError, match="packet build failed"):
        _delivery().build(conn, _request(
            run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=False,
            wake_note="WAKENOTE fail", handoff=HANDOFF))
    assert _manifest_rows(conn) == []


# ---- fail-closed: missing required / illegal / cross-workflow -------------


def test_missing_required_fails_closed_no_legacy(env):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-MISSING", stage="work",
        workflow_id=wf["id"], step_id="S-MISSING")

    with pytest.raises(context_packet.MissingRequiredInput) as exc:
        _delivery().build(conn, _request(
            run_id=run_id, task_id=task_id, slice_id="S-MISSING",
            cic_pending=True))
    assert "slice_contract" in str(exc.value)
    assert "retry" in str(exc.value).lower()
    rows = _manifest_rows(conn)
    assert [r["kind"] for r in rows] == ["context_packet"]
    assert rows[0]["delivery_status"] == "blocked"
    assert "slice_contract" in json.loads(rows[0]["missing_required_json"])
    assert rows[0]["total_chars"] == 0
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE action='context_packet.blocked'"
    ).fetchone()
    assert audit is not None
    payload = json.loads(audit["payload_json"])
    assert "slice_contract" in payload["missing"]
    assert "retry" in payload["reason"].lower()


def test_cross_workflow_address_fails_closed(env):
    conn, task_id = env
    other = tasks_service.create(conn, title="Other", description="x",
                                 repo="openssl", acceptance=["ok"])
    other_wf = wf_service.create_workflow(conn, other["id"], {
        "steps": [{"id": "S-OTHER", "title": "other", "role": "developer",
                   "acceptance": ["ok"]}]})
    local_wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-XWF", stage="work",
        workflow_id=local_wf["id"], step_id="S-OTHER")

    with pytest.raises(context_packet.InvalidContextAddress) as exc:
        _delivery().build(conn, _request(
            run_id=run_id, task_id=task_id, slice_id="S-OTHER",
            cic_pending=True))
    assert "rejected" in str(exc.value).lower()
    assert other_wf["id"] in str(exc.value) or "S-OTHER" in str(exc.value)
    rows = _manifest_rows(conn)
    assert [r["kind"] for r in rows] == ["context_packet"]
    assert rows[0]["delivery_status"] == "blocked"
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE action='context_packet.blocked'"
    ).fetchone()
    assert audit is not None
    assert "rejected" in json.loads(
        audit["payload_json"])["reason"].lower()


def test_forbidden_block_fails_closed_with_audit(env, monkeypatch):
    conn, task_id = env
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-FORBIDDEN", stage="work",
        workflow_id=wf["id"], step_id="S1")
    monkeypatch.setitem(
        context_packet.FORBIDDEN_BLOCKS,
        context_packet.ADDRESS_FLAT_SLICE,
        ("slice_contract",))
    with pytest.raises(context_packet.ForbiddenBlockIncluded) as exc:
        _delivery().build(conn, _request(
            run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=True))
    assert "slice_contract" in str(exc.value)
    rows = _manifest_rows(conn)
    assert [r["kind"] for r in rows] == ["context_packet"]
    assert rows[0]["delivery_status"] == "blocked"
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE action='context_packet.blocked'"
    ).fetchone()
    assert audit is not None
    payload = json.loads(audit["payload_json"])
    assert "slice_contract" in payload["forbidden"]


def test_global_address_requires_role_and_delivers_queued_input(env):
    conn, _task_id = env
    with pytest.raises(context_packet.InvalidContextAddress) as exc:
        _delivery().build(conn, _request(
            role="", run_id=None, task_id=None, cic_pending=True))
    assert "role_slug" in str(exc.value)

    run_id = _make_run(conn, "T1", run_id="R-GLOBAL", stage=None,
                       prompt="GLOBAL-PROMPT")
    conn.execute(
        "UPDATE runs SET task_id=NULL WHERE id=?", (run_id,))
    conn.commit()
    result = _delivery().build(conn, _request(
        run_id=run_id, task_id=None, cic_pending=True, body="GLOBAL-INPUT"))
    assert result.path == "context_packet"
    assert "GLOBAL-INPUT" in result.rendered_text
    row = _manifest_rows(conn)[0]
    payload = json.loads(row["context_packet_json"])
    assert payload["address_type"] == context_packet.ADDRESS_GLOBAL


# ---- manifest / public contract ------------------------------------------


def test_manifest_disabled_returns_disabled_result(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_MANIFEST_ENABLED", False)
    result = _delivery().build(conn, _request(
        run_id="R-NOMANIFEST", task_id=task_id, cic_pending=True))
    assert result.path == "context_packet"
    assert result.manifest.id is None
    assert result.manifest.status == "disabled"
    assert _manifest_rows(conn) == []


def test_builder_public_signatures_and_defaults_preserved():
    import inspect

    packet_defaults = inspect.signature(
        context_packet.build_context_packet).parameters
    assert packet_defaults["warm"].default is False
    assert packet_defaults["handoff"].default is None
    assert packet_defaults["allow_blocked"].default is False

    cic_defaults = inspect.signature(ContextEngineMixin._build_cic).parameters
    assert cic_defaults["run_id"].default is None
    assert cic_defaults["slice_key"].default is None
    assert cic_defaults["memo"].default is None
    assert cic_defaults["slice_id"].kind is inspect.Parameter.KEYWORD_ONLY


def test_context_delivery_request_uses_canonical_fields_and_single_build_seam():
    import dataclasses

    assert not hasattr(context_delivery.ContextDelivery, "deliver")
    assert not hasattr(context_delivery, "build_context_delivery")
    assert context_delivery.DELIVERY_PATHS == ("context_packet",)
    fields = {
        item.name
        for item in dataclasses.fields(context_delivery.ContextDeliveryRequest)
    }
    assert "cycle_key" in fields and "slice_id" in fields
    assert "slice_key" not in fields
