"""Run API：T42 migrate 到 cycle_key（保留 slice_key 兼容与旧行回退）。"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn  # noqa: E402
from anvil.util import now_iso  # noqa: E402
from tests.conftest import API, auth_headers, human_headers, task_payload  # noqa: E402


@pytest.fixture(autouse=True)
def _no_spawn(app):
    """只验证 run 记录与 API 契约：不拉起真实角色进程。"""
    app.state.orchestrator = None


async def test_start_run_accepts_cycle_key_and_returns_both(client, app):
    """创建 run 以 cycle_key 为入口；响应与 DB 同时保留 slice_key 兼容列。"""
    created = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_key": "cycle-api"},
        headers=human_headers(),
    )
    assert created.status_code == 201, created.text
    run = created.json()
    assert run["cycle_key"] == "cycle-api"
    assert run["slice_key"] == "cycle-api"

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT slice_key, cycle_key FROM runs WHERE id=?", (run["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert row["slice_key"] == "cycle-api"
    assert row["cycle_key"] == "cycle-api"


async def test_start_run_prefers_cycle_key_over_slice_key(client):
    created = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_key": "new", "slice_key": "old"},
        headers=human_headers(),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["cycle_key"] == "new"
    assert body["slice_key"] == "new"


async def test_start_run_cycle_key_and_slice_key_are_idempotent_together(client):
    """同一逻辑 cycle 用新字段或旧字段重复指派，都复用同一个活跃 run。"""
    await client.post(
        f"{API}/tasks", json=task_payload(id_="T-RUN-IDEM", assignees=["qa-role"]),
        headers=auth_headers(),
    )
    first = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "task_id": "T-RUN-IDEM",
              "cycle_key": "shared-cycle"},
        headers=human_headers(),
    )
    assert first.status_code == 201, first.text

    legacy = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "task_id": "T-RUN-IDEM",
              "slice_key": "shared-cycle"},
        headers=human_headers(),
    )
    assert legacy.status_code == 201, legacy.text
    assert legacy.json()["id"] == first.json()["id"]

    preferred = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "task_id": "T-RUN-IDEM",
              "cycle_key": "shared-cycle"},
        headers=human_headers(),
    )
    assert preferred.json()["id"] == first.json()["id"]


async def test_run_read_falls_back_to_slice_key_for_legacy_row(client, app):
    """升级前只有 slice_key 的行仍可读，读模型补出 cycle_key。"""
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, status, started_at, slice_key) "
            "VALUES ('R-LEGACY','qa-role','running',?,'legacy-cycle')",
            (now_iso(),),
        )
        conn.commit()
    finally:
        conn.close()

    got = await client.get(f"{API}/runs/R-LEGACY", headers=human_headers())
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["slice_key"] == "legacy-cycle"
    assert body["cycle_key"] == "legacy-cycle"
