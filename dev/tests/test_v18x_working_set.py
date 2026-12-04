"""v1.8x #223: entry materials + Working Set.

Public seams under test:

- ``working_set.record_delivery`` / ``record_read`` record engine delivery and
  actual reads keyed by material + slice + attempt, distinguishing inline from
  reference delivery.
- ``working_set.submit_working_set`` is the first-Slice completion gate: a
  must-read material without both a delivery and a read blocks publication, and
  the Working Set is published only after structural validation (cycle
  acceptance is never consulted).
- Every Cycle (including a defensive single-Slice Cycle) publishes a Working
  Set; a failed first Slice publishes nothing and a re-run is idempotent.
- ``working_set.bind_working_set`` binds a specific published version for a
  subsequent Slice; resolvers never auto-follow the latest version.
- The HTTP API exposes delivery/read, working-set and binding routes.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from anvil.db import connect, open_conn
from anvil.services import context_packet
from anvil.services import cycle_split_plan as plan_service
from anvil.services import loop_slices
from anvil.services import roles as roles_service
from anvil.services import workflow as wf_service
from anvil.services import working_set as ws_service
from anvil.util import ConflictError, now_iso

PLAN = {
    "cycles": [
        {
            "cycle_key": "C1",
            "title": "C1",
            "delivers": ["impl-done"],
            "acceptance": ["impl accepted"],
            "entry": ["read cycle brief"],
            "materials": [
                {"kind": "note", "ref": "cycle-brief", "must_read": True},
                {"kind": "file", "ref": "optional-file"},
            ],
            "slice_order": ["impl", "build", "verify"],
            "entry_logical_step_id": "impl",
            "role_overrides": {
                "impl": "developer", "build": "developer", "verify": "tester"},
            "logical_steps": [
                {"logical_step_id": "impl", "title": "实现"},
                {"logical_step_id": "build", "title": "构建",
                 "depends_on": ["impl"]},
                {"logical_step_id": "verify", "title": "验证",
                 "depends_on": ["build"], "verifier_role": "auditor"},
            ],
        },
    ]
}

WS_CONTENT = {
    "scope": "JWT 校验修复范围内的实现结果",
    "constraints": ["不改变公开 API"],
    "open_questions": ["是否需要兼容旧 token"],
    "artifacts": [{"kind": "commit", "ref": "git:abc123"}],
    "next_steps": ["补齐负例测试"],
}


def _conn(tmp_path):
    conn = connect(str(tmp_path / "working-set.db"))
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','ws','todo',?,?)", (now, now))
    for slug in ("developer", "tester", "auditor"):
        roles_service.create(conn, slug=slug, display_name=slug, definition={})
    conn.commit()
    wf = wf_service.create_workflow(conn, "T1", {
        "steps": [{"id": "P1", "title": "split", "role": "developer",
                   "kind": "plan_slices"}],
    })
    return conn, wf["id"]


def _published(conn, wid):
    submitted = plan_service.submit_split_plan(conn, wid, "L1", "P1", PLAN)
    published = plan_service.publish_split_plan(conn, submitted["plan_id"])
    cycle = published["cycles"][0]
    materials = [
        dict(row) for row in conn.execute(
            "SELECT * FROM cycle_materials WHERE cycle_id=? "
            "ORDER BY must_read DESC, material_id", (cycle["cycle_id"],))
    ]
    slices = {
        row["logical_step_id"]: dict(row)
        for row in loop_slices.cycle_slices(conn, wid, cycle["cycle_id"])
    }
    return cycle, materials, slices


def _deliver_and_read(conn, material, slice_row, attempt="A1", mode="inline"):
    ws_service.record_delivery(
        conn, material_id=material["material_id"],
        slice_id=slice_row["slice_id"], attempt_id=attempt, mode=mode,
        content={"text": "cycle brief"} if mode == "inline" else None,
        ref=material["ref"])
    return ws_service.record_read(
        conn, material_id=material["material_id"],
        slice_id=slice_row["slice_id"], attempt_id=attempt)


# ---- Deliveries and reads -------------------------------------------------


def test_deliveries_and_reads_key_by_material_slice_attempt_and_mode(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        _cycle, materials, slices = _published(conn, wid)
        must_read, optional = materials[0], materials[1]
        impl = slices["impl"]

        delivery = ws_service.record_delivery(
            conn, material_id=must_read["material_id"],
            slice_id=impl["slice_id"], attempt_id="A1", mode="inline",
            content={"text": "cycle brief"}, ref=must_read["ref"])
        assert delivery["delivery_mode"] == "inline"

        # Same material + slice + attempt is one delivery (idempotent).
        again = ws_service.record_delivery(
            conn, material_id=must_read["material_id"],
            slice_id=impl["slice_id"], attempt_id="A1", mode="inline",
            content={"text": "cycle brief"}, ref=must_read["ref"])
        assert again["delivery_id"] == delivery["delivery_id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM entry_material_deliveries "
            "WHERE material_id=?", (must_read["material_id"],)).fetchone()[0] == 1

        # A new attempt is a distinct delivery.
        ws_service.record_delivery(
            conn, material_id=must_read["material_id"],
            slice_id=impl["slice_id"], attempt_id="A2", mode="reference",
            ref=must_read["ref"])
        assert conn.execute(
            "SELECT COUNT(*) FROM entry_material_deliveries "
            "WHERE material_id=?", (must_read["material_id"],)).fetchone()[0] == 2

        read = ws_service.record_read(
            conn, material_id=must_read["material_id"],
            slice_id=impl["slice_id"], attempt_id="A1")
        assert read["delivery_mode"] == "inline"

        # A second material delivered by reference keeps its own mode.
        ref = ws_service.record_delivery(
            conn, material_id=optional["material_id"],
            slice_id=impl["slice_id"], attempt_id="A1", mode="reference",
            ref=optional["ref"])
        assert ref["delivery_mode"] == "reference"

        state = ws_service.entry_material_state(
            conn, impl["slice_id"], attempt_id="A1")
        by_id = {row["material_id"]: row for row in state}
        assert by_id[must_read["material_id"]]["delivered"] is True
        assert by_id[must_read["material_id"]]["read"] is True
        assert by_id[optional["material_id"]]["delivered"] is True
        assert by_id[optional["material_id"]]["read"] is False
    finally:
        conn.close()


def test_read_requires_a_delivery_and_unknown_material_is_rejected(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        cycle, materials, slices = _published(conn, wid)
        impl = slices["impl"]
        with pytest.raises(ConflictError):
            ws_service.record_read(
                conn, material_id=materials[0]["material_id"],
                slice_id=impl["slice_id"], attempt_id="A1")
        with pytest.raises(ConflictError):
            ws_service.record_delivery(
                conn, material_id="mat_missing", slice_id=impl["slice_id"],
                attempt_id="A1", mode="inline", content="x")
    finally:
        conn.close()


# ---- First Slice admission / publication ---------------------------------


def test_first_slice_cannot_publish_without_required_reads(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        cycle, materials, slices = _published(conn, wid)
        must_read, _optional = materials[0], materials[1]
        impl = slices["impl"]

        with pytest.raises(ConflictError) as exc:
            ws_service.submit_working_set(
                conn, impl["slice_id"], WS_CONTENT, attempt_id="A1")
        assert must_read["material_id"] in str(exc.value)
        assert _ws_count(conn, cycle["cycle_id"]) == 0

        # Delivery without a read still blocks.
        ws_service.record_delivery(
            conn, material_id=must_read["material_id"],
            slice_id=impl["slice_id"], attempt_id="A1", mode="inline",
            content={"text": "cycle brief"})
        with pytest.raises(ConflictError):
            ws_service.submit_working_set(
                conn, impl["slice_id"], WS_CONTENT, attempt_id="A1")
        assert _ws_count(conn, cycle["cycle_id"]) == 0

        ws_service.record_read(
            conn, material_id=must_read["material_id"],
            slice_id=impl["slice_id"], attempt_id="A1")
        published = ws_service.submit_working_set(
            conn, impl["slice_id"], WS_CONTENT, attempt_id="A1",
            submitter="developer")
        assert published["status"] == "published"
        assert published["version"] == 1
        assert published["published_by"] == "engine"
        assert published["source_slice_id"] == impl["slice_id"]
        assert json.loads(published["content_json"])["scope"] == WS_CONTENT["scope"]
    finally:
        conn.close()


def test_structural_validation_blocks_publication_without_acceptance(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        _cycle, materials, slices = _published(conn, wid)
        impl = slices["impl"]
        _deliver_and_read(conn, materials[0], impl)

        broken = dict(WS_CONTENT)
        broken.pop("next_steps")
        with pytest.raises(ConflictError):
            ws_service.submit_working_set(
                conn, impl["slice_id"], broken, attempt_id="A1")
        assert conn.execute(
            "SELECT COUNT(*) FROM cycle_working_sets").fetchone()[0] == 0

        # Cycle acceptance was never required: publishing succeeds with the
        # structurally complete content even though no acceptance evidence
        # exists for the Cycle.
        published = ws_service.submit_working_set(
            conn, impl["slice_id"], WS_CONTENT, attempt_id="A1")
        assert published["version"] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM acceptance_evidence").fetchone()[0] == 0
    finally:
        conn.close()


def test_first_slice_rerun_is_idempotent(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        cycle, materials, slices = _published(conn, wid)
        impl = slices["impl"]
        _deliver_and_read(conn, materials[0], impl)

        first = ws_service.submit_working_set(
            conn, impl["slice_id"], WS_CONTENT, attempt_id="A1")
        again = ws_service.submit_working_set(
            conn, impl["slice_id"], WS_CONTENT, attempt_id="A1")
        assert again["working_set_id"] == first["working_set_id"]
        assert _ws_count(conn, cycle["cycle_id"]) == 1

        changed = dict(WS_CONTENT)
        changed["scope"] = "不同内容"
        with pytest.raises(ConflictError):
            ws_service.submit_working_set(
                conn, impl["slice_id"], changed, attempt_id="A1")
        assert _ws_count(conn, cycle["cycle_id"]) == 1
    finally:
        conn.close()


# ---- Bindings -------------------------------------------------------------


def test_subsequent_slice_binds_published_version_and_never_follows_latest(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        cycle, materials, slices = _published(conn, wid)
        impl, build = slices["impl"], slices["build"]
        _deliver_and_read(conn, materials[0], impl)
        v1 = ws_service.submit_working_set(
            conn, impl["slice_id"], WS_CONTENT, attempt_id="A1")

        v2 = ws_service.publish_working_set(
            conn, cycle["cycle_id"], {**WS_CONTENT, "scope": "第二版"},
            source_slice_id=impl["slice_id"], submitter="developer",
            reason="补充约束")
        assert v2["version"] == 2
        assert conn.execute(
            "SELECT status FROM cycle_working_sets WHERE working_set_id=?",
            (v1["working_set_id"],)).fetchone()[0] == "superseded"

        # No binding yet: a subsequent Slice must not silently pick v2/latest.
        assert ws_service.resolve_bound_working_set(
            conn, build["slice_id"]) is None
        blocked = context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wid, slice_id=build["slice_id"],
            role_slug="developer", allow_blocked=True)
        assert "working_set" in blocked.missing_required

        binding = ws_service.bind_working_set(
            conn, build["slice_id"], working_set_id=v1["working_set_id"])
        assert binding["working_set_id"] == v1["working_set_id"]
        assert binding["version"] == 1
        assert ws_service.resolve_bound_working_set(
            conn, build["slice_id"])["version"] == 1

        # Re-binding the same version is idempotent; v2 is still not adopted.
        same = ws_service.bind_working_set(
            conn, build["slice_id"], working_set_id=v1["working_set_id"])
        assert same["binding_id"] == binding["binding_id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM working_set_bindings WHERE slice_id=? "
            "AND superseded_at IS NULL", (build["slice_id"],)).fetchone()[0] == 1

        # Mark the dependency done so the packet is otherwise complete; the
        # Working Set block must expose the bound v1, not the latest v2.
        conn.execute(
            "UPDATE workflow_slices SET status='approved' WHERE slice_id=?",
            (impl["slice_id"],))
        conn.commit()
        packet = context_packet.build_context_packet(
            conn, task_id="T1", workflow_id=wid, slice_id=build["slice_id"],
            role_slug="developer")
        block = next(b for b in packet.blocks if b.get("name") == "working_set")
        assert block["version"] == "1"
        rendered = packet.render()
        assert "版本：1" in rendered
        assert "版本：2" not in rendered
        # The bound Working Set content is delivered; raw entry materials are not.
        assert "不改变公开 API" in rendered
        assert "cycle brief" not in rendered
    finally:
        conn.close()


def test_binding_only_accepts_a_published_version(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        cycle, _materials, slices = _published(conn, wid)
        conn.execute(
            "INSERT INTO cycle_working_sets "
            "(working_set_id, cycle_id, workflow_id, version, status, "
            " content_json, source_slice_id, published_by, published_at, "
            " created_at) VALUES ('ws-draft',?,?,1,'draft','{}',?,'agent',?,?)",
            (cycle["cycle_id"], wid, slices["impl"]["slice_id"], now_iso(),
             now_iso()))
        conn.commit()
        with pytest.raises(ConflictError):
            ws_service.bind_working_set(
                conn, slices["build"]["slice_id"],
                working_set_id="ws-draft")
        with pytest.raises(ConflictError):
            ws_service.bind_working_set(
                conn, slices["impl"]["slice_id"],
                working_set_id="ws-draft")
    finally:
        conn.close()


# ---- HTTP API -------------------------------------------------------------


@pytest.mark.asyncio
async def test_working_set_http_api(client, app):
    from tests.conftest import auth_headers

    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T-API','ws api','todo',?,?)", (now_iso(), now_iso()))
        for slug in ("developer", "tester", "auditor"):
            roles_service.create(conn, slug=slug, display_name=slug,
                                 definition={})
        conn.commit()
        wid = wf_service.create_workflow(conn, "T-API", {
            "steps": [{"id": "P1", "title": "split", "role": "developer",
                       "kind": "plan_slices"}],
        })["id"]
        cycle, materials, slices = _published(conn, wid)
        impl, build = slices["impl"], slices["build"]
        material_id = materials[0]["material_id"]
    finally:
        conn.close()

    headers = auth_headers()
    api = "/api/v1"

    state = await client.get(
        f"{api}/slices/{impl['slice_id']}/entry-materials",
        params={"attempt_id": "A1"}, headers=headers)
    assert state.status_code == 200, state.text
    assert any(row["material_id"] == material_id
               for row in state.json()["materials"])

    delivered = await client.post(
        f"{api}/slices/{impl['slice_id']}/entry-material-deliveries",
        json={"material_id": material_id, "attempt_id": "A1",
              "mode": "inline", "content": {"text": "brief"}},
        headers=headers)
    assert delivered.status_code == 200, delivered.text
    assert delivered.json()["delivery_mode"] == "inline"

    blocked = await client.post(
        f"{api}/slices/{impl['slice_id']}/working-set",
        json={"content": WS_CONTENT, "attempt_id": "A1"}, headers=headers)
    assert blocked.status_code == 409, blocked.text

    read = await client.post(
        f"{api}/slices/{impl['slice_id']}/entry-material-reads",
        json={"material_id": material_id, "attempt_id": "A1"}, headers=headers)
    assert read.status_code == 200, read.text

    published = await client.post(
        f"{api}/slices/{impl['slice_id']}/working-set",
        json={"content": WS_CONTENT, "attempt_id": "A1",
              "submitter": "developer"}, headers=headers)
    assert published.status_code == 201, published.text
    working_set_id = published.json()["working_set_id"]

    bound = await client.post(
        f"{api}/slices/{build['slice_id']}/working-set-binding",
        json={"working_set_id": working_set_id}, headers=headers)
    assert bound.status_code == 201, bound.text
    assert bound.json()["version"] == 1

    listing = await client.get(
        f"{api}/cycles/{cycle['cycle_id']}/working-sets", headers=headers)
    assert listing.status_code == 200, listing.text
    assert listing.json()["working_sets"][0]["version"] == 1


def _ws_count(conn, cycle_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM cycle_working_sets WHERE cycle_id=?",
        (cycle_id,)).fetchone()[0]


# ---- Transaction boundaries (#237) ---------------------------------------


def test_failed_publish_rolls_back_and_keeps_previous_version_published(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        cycle, _materials, slices = _published(conn, wid)
        entry = next(row for row in slices.values() if row["is_entry_slice"])
        first = ws_service.publish_working_set(
            conn, cycle["cycle_id"], WS_CONTENT, source_slice_id=entry["slice_id"])
        assert first["version"] == 1

        # Force the next INSERT (after the supersede UPDATE) to fail. The whole
        # publish transaction must roll back, leaving version 1 published.
        conn.execute(
            "CREATE TRIGGER fail_ws_insert BEFORE INSERT ON cycle_working_sets "
            "BEGIN SELECT RAISE(ABORT, 'boom'); END")
        with pytest.raises(sqlite3.IntegrityError):
            ws_service.publish_working_set(
                conn, cycle["cycle_id"], {**WS_CONTENT, "scope": "changed"},
                source_slice_id=entry["slice_id"])

        rows = conn.execute(
            "SELECT working_set_id, version, status FROM cycle_working_sets "
            "WHERE cycle_id=? ORDER BY version", (cycle["cycle_id"],)).fetchall()
        assert [(row["version"], row["status"]) for row in rows] == [(1, "published")]
        assert rows[0]["working_set_id"] == first["working_set_id"]
    finally:
        conn.close()


def test_double_publish_supersedes_once_without_losing_versions(tmp_path):
    conn, wid = _conn(tmp_path)
    try:
        cycle, _materials, slices = _published(conn, wid)
        entry = next(row for row in slices.values() if row["is_entry_slice"])
        first = ws_service.publish_working_set(
            conn, cycle["cycle_id"], WS_CONTENT, source_slice_id=entry["slice_id"])
        second = ws_service.publish_working_set(
            conn, cycle["cycle_id"], {**WS_CONTENT, "scope": "v2"},
            source_slice_id=entry["slice_id"])
        assert (first["version"], second["version"]) == (1, 2)
        rows = conn.execute(
            "SELECT version, status, superseded_by FROM cycle_working_sets "
            "WHERE cycle_id=? ORDER BY version", (cycle["cycle_id"],)).fetchall()
        assert [(row["version"], row["status"]) for row in rows] == [
            (1, "superseded"), (2, "published")]
        assert rows[0]["superseded_by"] == second["working_set_id"]
        published = conn.execute(
            "SELECT COUNT(*) FROM cycle_working_sets WHERE cycle_id=? "
            "AND status='published'", (cycle["cycle_id"],)).fetchone()[0]
        assert published == 1
    finally:
        conn.close()
