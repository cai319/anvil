"""#378: optional Loop summary handoff between Cycles.

Per physical Slice Native Session isolation stays unchanged. The only new
behaviour is an opt-in (``LOOP_CARRY_SUMMARY``, default off) cold-CIC block that
carries the **previous Cycle's same Logical Step** summary plus an evidence
pointer. It must scope by canonical ``loop_item_id``/``cycle_id`` so nested
loops never borrow another loop's Cycle, and it must never inject raw
conversation from sibling Slices.
"""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import context_engine
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services.daemon_common import context_key
from anvil.services.memory_tiers import estimate_tokens
from anvil.util import now_iso

TOKEN_LIMIT = 500


def _env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "agents" / "dev").mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", data / "agents")
    conn = connect(str(tmp_path / "carry.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','loop carry','in_progress',?,?)", (now, now))
    for slug in ("dev", "qa"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    return conn


def _loop_workflow(conn, *, nested=False):
    body = [{"id": "impl", "title": "impl", "role": "dev"}]
    if nested:
        body.append({
            "id": "inner", "title": "inner", "loop": {
                "cycles": [{"key": "c1"}, {"key": "c2"}],
                "body": [{"id": "scan", "title": "scan", "role": "qa"}],
            },
        })
    definition = {"steps": [{
        "id": "L", "title": "outer", "role": "dev",
        "loop": {
            "cycles": [{"key": "c1"}, {"key": "c2"}],
            "body": body,
        },
    }]}
    return wf_service.create_workflow(conn, "T1", definition)["id"]


def _approve_slice(conn, workflow_id, step_id, summary, *, evidence=None):
    conn.execute(
        "UPDATE workflow_steps SET status='approved', summary=?, evidence_json=? "
        "WHERE workflow_id=? AND step_id=?",
        (summary, json.dumps(evidence or [], ensure_ascii=False),
         workflow_id, step_id))
    conn.execute(
        "UPDATE workflow_slices SET status='approved' "
        "WHERE workflow_id=? AND slice_id=?", (workflow_id, step_id))
    conn.commit()


def _carry_block(conn, *, slice_id, slice_key):
    blocks = context_engine.build_context_blocks(
        conn, "dev", "T1", slice_key=slice_key, slice_id=slice_id)
    return next(
        (block for block in blocks if block.get("name") == "loop_carry"), None)


def test_flag_off_keeps_v186_cic_without_carry_block(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOOP_CARRY_SUMMARY", False)
    conn = _env(tmp_path, monkeypatch)
    try:
        wid = _loop_workflow(conn)
        _approve_slice(conn, wid, "L.c1.impl", "PREV-IMPL-SUMMARY")
        assert _carry_block(
            conn, slice_id="L.c2.impl", slice_key="c2") is None
    finally:
        conn.close()


def test_flag_on_carries_previous_cycle_same_logical_step_only(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOOP_CARRY_SUMMARY", True)
    conn = _env(tmp_path, monkeypatch)
    try:
        wid = _loop_workflow(conn)
        _approve_slice(
            conn, wid, "L.c1.impl", "PREV-IMPL-SUMMARY",
            evidence=[{"kind": "commit", "ref": "abc123"}])
        _approve_slice(conn, wid, "L.c1.review", "SIBLING-REVIEW-SUMMARY")
        # A raw sibling dialogue marker must never leak into the handoff.
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
            "created_at) VALUES ('T1','dev','comment',?,?)",
            (json.dumps({"body": "RAW-SIBLING-DIALOGUE"}), now_iso()))
        conn.commit()

        block = _carry_block(conn, slice_id="L.c2.impl", slice_key="c2")
        assert block is not None
        text = block["text"]
        assert "PREV-IMPL-SUMMARY" in text
        assert "abc123" in text  # evidence pointer
        assert "SIBLING-REVIEW-SUMMARY" not in text
        assert "RAW-SIBLING-DIALOGUE" not in text
        assert estimate_tokens(text) <= TOKEN_LIMIT
    finally:
        conn.close()


def test_first_cycle_has_no_handoff(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOOP_CARRY_SUMMARY", True)
    conn = _env(tmp_path, monkeypatch)
    try:
        _loop_workflow(conn)
        assert _carry_block(
            conn, slice_id="L.c1.impl", slice_key="c1") is None
    finally:
        conn.close()


def test_nested_loops_use_their_own_previous_cycle(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOOP_CARRY_SUMMARY", True)
    conn = _env(tmp_path, monkeypatch)
    try:
        wid = _loop_workflow(conn, nested=True)
        _approve_slice(conn, wid, "L.c1.impl", "OUTER-IMPL-SUMMARY")
        _approve_slice(
            conn, wid, "L.c1.inner.c1.scan", "NESTED-SCAN-SUMMARY")
        # Outer loop's c2 impl is not a predecessor of the nested cycle.
        _approve_slice(conn, wid, "L.c2.impl", "OUTER-C2-IMPL-SUMMARY")
        # Another occurrence of the same nested loop must not leak either.
        _approve_slice(
            conn, wid, "L.c2.inner.c1.scan", "OTHER-NESTED-SCAN-SUMMARY")

        block = _carry_block(
            conn, slice_id="L.c1.inner.c2.scan", slice_key="c2")
        assert block is not None
        text = block["text"]
        assert "NESTED-SCAN-SUMMARY" in text
        assert "OUTER-IMPL-SUMMARY" not in text
        assert "OUTER-C2-IMPL-SUMMARY" not in text
        assert "OTHER-NESTED-SCAN-SUMMARY" not in text
    finally:
        conn.close()


def test_large_previous_summary_is_clipped_to_token_limit(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOOP_CARRY_SUMMARY", True)
    conn = _env(tmp_path, monkeypatch)
    try:
        wid = _loop_workflow(conn)
        _approve_slice(
            conn, wid, "L.c1.impl", "LONG-SUMMARY-" + "x" * 8000)
        block = _carry_block(conn, slice_id="L.c2.impl", slice_key="c2")
        assert block is not None
        assert estimate_tokens(block["text"]) <= TOKEN_LIMIT
    finally:
        conn.close()


def _canonical_cycles(conn):
    """Cycles published from a split plan store ``blocked_by_json`` as keys."""
    from anvil.services.loop_carry import _hid

    wid, loop_item_id = "W-CANON", "loop-canon"
    now = now_iso()
    cycle_ids = {
        key: _hid("cyc_", wid, loop_item_id, key)
        for key in ("c1", "c2", "c3")
    }
    for key in ("c1", "c2", "c3"):
        conn.execute(
            "INSERT INTO cycles (cycle_id, workflow_id, loop_item_id, cycle_key, "
            "title, blocked_by_json, split_plan_id, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (cycle_ids[key], wid, loop_item_id, key, key,
             '["c1"]' if key == "c3" else "[]", "plan-canon", now))
        slice_id = f"S-{key}"
        conn.execute(
            "INSERT INTO workflow_slices (id, workflow_id, slice_id, step_id, "
            "logical_step_id, cycle_id, cycle_key, loop_item_id, slice_kind, "
            "title, role_slug, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"ws-{key}", wid, slice_id, slice_id, "impl", cycle_ids[key], key,
             loop_item_id, "loop_body", key, "dev", now, now))
        conn.execute(
            "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
            "status, summary, body_step_id, cycle_key, slice_kind, loop_id, "
            "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (wid, slice_id, key, "dev", "approved", f"SUMMARY-{key}", "impl",
             key, "loop_body", loop_item_id, now))
    conn.commit()
    return wid, loop_item_id


def test_blocked_by_keys_resolve_to_the_declared_predecessor(
        tmp_path, monkeypatch):
    """published ``blocked_by_json`` holds cycle keys (c1), not canonical ids.

    With rowid order c1, c2, c3 the c3 handoff must come from its declared
    blocker c1, never the rowid-adjacent c2.
    """
    monkeypatch.setattr(config, "LOOP_CARRY_SUMMARY", True)
    conn = _env(tmp_path, monkeypatch)
    try:
        _canonical_cycles(conn)
        block = _carry_block(conn, slice_id="S-c3", slice_key="c3")
        assert block is not None
        assert "SUMMARY-c1" in block["text"]
        assert "SUMMARY-c2" not in block["text"]
    finally:
        conn.close()


def test_cycles_keep_distinct_native_session_context_keys():
    """The handoff adds text, never a shared Cycle/Slice session identity."""
    assert context_key("T1", "c1", slice_id="L.c1.impl") != context_key(
        "T1", "c2", slice_id="L.c2.impl")
    assert context_key("T1", "c1", slice_id="L.c1.impl") == (
        "T1::slice::L.c1.impl")
