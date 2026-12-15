"""ContextDelivery facade: three builder paths, flags, handoff and manifest.

Public seams under test:
- ``ContextDelivery.build(conn, request)`` returns rendered text, one manifest
  result and a handoff acknowledgement;
- legacy CIC, ``context_assembler`` and ``context_packet`` remain internal
  adapters with existing flags/defaults and output;
- pending handoff is injected exactly once and one manifest row is written per
  delivery (including blocked-packet fallback).
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import (
    context_assembler, context_delivery, context_manifest, context_packet,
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
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", False)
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


# ---- legacy CIC path ------------------------------------------------------


def test_legacy_cold_path_uses_cic_once_and_writes_one_manifest(
        env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_ASSEMBLER_V2", False)
    run_id = "R-LEG"
    task_prefix = f"当前任务 ID：{task_id}\n\n"
    body = "LEGACYBODY 任务输入"

    expected = ContextEngineMixin()._build_cic(
        conn, "developer", task_id, run_id=run_id) + "\n\n" + task_prefix + body
    conn.execute("DELETE FROM context_manifests")
    conn.commit()

    calls = []
    original = context_manifest.record

    def _spy(*args, **kwargs):
        calls.append(kwargs.get("kind"))
        return original(*args, **kwargs)

    monkeypatch.setattr(context_manifest, "record", _spy)
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, cic_pending=True,
        task_prefix=task_prefix, body=body))

    assert result.path == "legacy"
    assert result.rendered_text == expected
    assert calls == ["cic"]
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "cic"
    assert result.manifest.id == rows[0]["id"]
    assert result.manifest.status == "recorded"
    assert result.handoff.injected is False
    assert result.handoff.pending is False


def test_legacy_cold_path_keeps_handoff_and_body_single_injection(env):
    """Legacy prefix is not built by the caller: handoff injected once by facade."""
    conn, task_id = env
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id="R-LEG-HO", task_id=task_id, cic_pending=True,
        handoff=HANDOFF, handoff_selected_ids=(7, 8),
        context_hint="HINT-CONTEXT\n", task_prefix="PREFIX-TASK\n",
        body="BODY-TEXT"))

    assert result.path == "legacy"
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert result.rendered_text.endswith("BODY-TEXT")
    assert result.handoff.injected is True
    assert result.handoff.pending is True
    assert result.handoff.selected_ids == (7, 8)
    assert len(_manifest_rows(conn)) == 1


def test_assembler_flag_off_selects_legacy_path(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_ASSEMBLER_V2", False)
    _make_run(conn, task_id, run_id="R-PLAN", stage="planning")
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id="R-PLAN", task_id=task_id, cic_pending=True))
    assert result.path == "legacy"
    assert _manifest_rows(conn)[0]["kind"] == "cic"


# ---- context_assembler path -----------------------------------------------


def test_assembler_cold_path_matches_build_wake_packet(env):
    conn, task_id = env
    run_id = _make_run(conn, task_id, run_id="R-ASM", stage="planning")
    kwargs = dict(
        run_id=run_id, role="developer", task_id=task_id, stage="planning",
        warm=False, slice_key=None, wake_note="WAKENOTE assembler")
    expected = context_assembler.build_wake_packet(conn, **kwargs).render()

    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, cic_pending=True,
        wake_note="WAKENOTE assembler"))

    assert result.path == "context_assembler"
    assert result.rendered_text == expected
    assert "WAKENOTE assembler" in result.rendered_text
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "packet"
    assert rows[0]["stage"] == "planning"
    assert result.manifest.id == rows[0]["id"]


def test_assembler_warm_path_injects_handoff_once(env):
    conn, task_id = env
    run_id = _make_run(
        conn, task_id, run_id="R-WARM-ASM", stage="reply",
        native_session_id="sess-warm")
    expected = context_assembler.build_wake_packet(
        conn, run_id=run_id, role="developer", task_id=task_id, stage="reply",
        warm=True, slice_key=None, slice_id=None, wake_note="WAKENOTE warm",
        handoff=HANDOFF).render()

    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, cic_pending=False,
        wake_note="WAKENOTE warm", handoff=HANDOFF,
        handoff_selected_ids=(11, 12)))

    assert result.path == "context_assembler"
    assert result.warm is True
    assert result.rendered_text == expected
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert result.handoff.injected is True
    assert result.handoff.pending is True
    assert result.handoff.selected_ids == (11, 12)
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "packet"


def test_warm_delta_generic_flag_off_falls_back_to_legacy_direct(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_ASSEMBLER_V2", False)
    _make_run(conn, task_id, run_id="R-WARM-LEG", stage="task",
              native_session_id="sess-warm")
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id="R-WARM-LEG", task_id=task_id, cic_pending=False,
        handoff=HANDOFF, context_hint="HINT\n", task_prefix="TASKPREFIX\n",
        body="FULLPROMPT"))
    assert result.path == "legacy"
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert result.rendered_text.endswith("FULLPROMPT")
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "legacy"


@pytest.mark.parametrize(
    "generic_enabled, expected_path, expected_kind",
    [(True, "context_assembler", "packet"), (False, "legacy", "legacy")])
def test_warm_delta_generic_flag_selects_delta_or_full_prompt(
        env, monkeypatch, generic_enabled, expected_path, expected_kind):
    conn, task_id = env
    monkeypatch.setattr(config, "WARM_DELTA_GENERIC", generic_enabled)
    run_id = _make_run(
        conn, task_id, run_id="R-TASK-WARM", stage="task",
        native_session_id="sess-warm")
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, cic_pending=False,
        wake_note="WAKENOTE task", body="FULLPROMPT"))

    assert result.path == expected_path
    assert result.warm is True
    if generic_enabled:
        assert "WAKENOTE task" in result.rendered_text
        assert "FULLPROMPT" not in result.rendered_text
    else:
        # Legacy full-prompt delivery carries the caller's rendered body.
        assert "FULLPROMPT" in result.rendered_text
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == expected_kind


# ---- context_packet path --------------------------------------------------


def test_context_packet_cold_path_matches_build_context_packet(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", True)
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-PKT", stage="work",
        workflow_id=wf["id"], step_id="S1")
    expected = context_packet.build_context_packet(
        conn, run_id=run_id, task_id=task_id, role_slug="developer",
        slice_id="S1", stage=None, warm=False,
        wake_note="WAKENOTE packet").render()

    result = context_delivery.ContextDelivery().build(conn, _request(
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


def test_context_packet_warm_path_injects_handoff_once(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", True)
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-PKT-WARM", stage="work",
        workflow_id=wf["id"], step_id="S1",
        native_session_id="sess-warm")
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=False,
        wake_note="WAKENOTE warm", handoff=HANDOFF,
        handoff_selected_ids=(21,)))

    assert result.path == "context_packet"
    assert result.warm is True
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert "HANDOFFUNIQUE" in result.rendered_text
    assert result.handoff.injected is True
    assert result.handoff.selected_ids == (21,)
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "context_packet"


def test_context_packet_flag_off_selects_assembler(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", False)
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-PKT-OFF", stage="planning",
        workflow_id=wf["id"], step_id="S1")
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=True))
    assert result.path == "context_assembler"
    assert _manifest_rows(conn)[0]["kind"] == "packet"


def test_warm_context_packet_failure_falls_back_to_assembler_with_one_handoff(
        env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", True)
    wf = _flat_workflow(conn, task_id)
    run_id = _make_run(
        conn, task_id, run_id="R-PKT-FAIL", stage="work",
        workflow_id=wf["id"], step_id="S1",
        native_session_id="sess-warm")

    def _boom(*args, **kwargs):
        raise RuntimeError("packet build failed")

    monkeypatch.setattr(context_packet, "build_context_packet", _boom)
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S1", cic_pending=False,
        wake_note="WAKENOTE fallback", handoff=HANDOFF))

    assert result.path == "context_assembler"
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert result.handoff.injected is True
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "packet"


# ---- blocked fallback + manifest single write -----------------------------


def test_blocked_packet_falls_back_and_writes_one_delivered_manifest(
        env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", True)
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=None, task_id=task_id, slice_id="S-MISSING",
        cic_pending=True))
    assert result.path == "legacy"
    assert result.blocked is True
    assert result.fallback_from == "context_packet"
    assert "slice_contract" in result.missing_required
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "cic"
    audit = conn.execute(
        "SELECT payload_json FROM audit WHERE action='context_packet.blocked'"
    ).fetchone()
    assert audit is not None
    assert "slice_contract" in json.loads(audit["payload_json"])["missing"]


def test_blocked_packet_fallback_to_assembler_keeps_metadata(
        env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_PACKET_V18X", True)
    run_id = _make_run(conn, task_id, run_id="R-BLOCK-ASM", stage="planning")
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=run_id, task_id=task_id, slice_id="S-MISSING",
        cic_pending=True))
    assert result.path == "context_assembler"
    assert result.blocked is True
    assert result.fallback_from == "context_packet"
    assert "slice_contract" in result.missing_required
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "packet"


def test_no_run_warm_direct_legacy_writes_one_legacy_manifest(env):
    conn, _task_id = env
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=None, task_id=None, cic_pending=False,
        handoff=HANDOFF, context_hint="HINT\n", body="DIRECT"))
    assert result.path == "legacy"
    assert result.rendered_text.count("## 你离开任务期间的新进展") == 1
    assert result.rendered_text.endswith("DIRECT")
    rows = _manifest_rows(conn)
    assert len(rows) == 1
    assert rows[0]["kind"] == "legacy"


# ---- public builder signatures/defaults unchanged -------------------------


def test_manifest_disabled_returns_disabled_result(env, monkeypatch):
    conn, task_id = env
    monkeypatch.setattr(config, "CONTEXT_MANIFEST_ENABLED", False)
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id="R-NOMANIFEST", task_id=task_id, cic_pending=True))
    assert result.manifest.id is None
    assert result.manifest.status == "disabled"
    assert _manifest_rows(conn) == []


def test_builder_public_signatures_and_flag_defaults_preserved():
    import inspect

    packet_defaults = inspect.signature(
        context_packet.build_context_packet).parameters
    assert packet_defaults["warm"].default is False
    assert packet_defaults["handoff"].default is None
    assert packet_defaults["allow_blocked"].default is False

    assembler_defaults = inspect.signature(
        context_assembler.build_wake_packet).parameters
    assert assembler_defaults["warm"].default is False
    assert assembler_defaults["handoff"].default is None
    assert assembler_defaults["dedupe_projection"].default is False

    cic_defaults = inspect.signature(ContextEngineMixin._build_cic).parameters
    assert cic_defaults["run_id"].default is None
    assert cic_defaults["slice_key"].default is None
    assert cic_defaults["memo"].default is None
    assert cic_defaults["slice_id"].kind is inspect.Parameter.KEYWORD_ONLY


def test_context_delivery_request_uses_canonical_fields_and_single_build_seam():
    import dataclasses

    assert not hasattr(context_delivery.ContextDelivery, "deliver")
    assert not hasattr(context_delivery, "build_context_delivery")
    fields = {
        item.name
        for item in dataclasses.fields(context_delivery.ContextDeliveryRequest)
    }
    assert "cycle_key" in fields and "slice_id" in fields
    assert "slice_key" not in fields


def test_legacy_manifest_maps_canonical_cycle_key_to_slice_key_column(env):
    conn, _task_id = env
    result = context_delivery.ContextDelivery().build(conn, _request(
        run_id=None, task_id=None, cycle_key="CYC-AUTH", cic_pending=False,
        context_hint="HINT\n", body="DIRECT"))
    assert result.path == "legacy"
    row = _manifest_rows(conn)[0]
    assert row["cycle_key"] == "CYC-AUTH"
