"""Run API：T42 migrate 到 cycle_key，T46 contract 响应只留 cycle_key（旧行仍回退可读）。"""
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


async def test_start_run_accepts_cycle_key_and_returns_cycle_only(client, app):
    """创建 run 以 cycle_key 为入口；响应只暴露 cycle_key，DB 仍双写兼容列。"""
    created = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "cycle_key": "cycle-api"},
        headers=human_headers(),
    )
    assert created.status_code == 201, created.text
    run = created.json()
    assert run["cycle_key"] == "cycle-api"
    assert "slice_key" not in run

    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT slice_key, cycle_key FROM runs WHERE id=?", (run["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert row["slice_key"] in (None, "")
    assert row["cycle_key"] == "cycle-api"


async def test_start_run_cycle_key_is_idempotent_and_slice_key_rejected(client):
    """同一逻辑 cycle 重复指派复用活跃 run；legacy slice_key 直接 422。"""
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
    assert legacy.status_code == 422, legacy.text
    assert "cycle_key" in str(legacy.json()["detail"])

    preferred = await client.post(
        f"{API}/runs",
        json={"role_slug": "qa-role", "task_id": "T-RUN-IDEM",
              "cycle_key": "shared-cycle"},
        headers=human_headers(),
    )
    assert preferred.json()["id"] == first.json()["id"]


async def test_run_read_uses_cycle_key_for_backfilled_row(client, app):
    """升级回填后的旧行按 cycle_key 读取，不再依赖 slice_key。"""
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, status, started_at, cycle_key) "
            "VALUES ('R-LEGACY','qa-role','running',?,'legacy-cycle')",
            (now_iso(),),
        )
        conn.commit()
    finally:
        conn.close()

    got = await client.get(f"{API}/runs/R-LEGACY", headers=human_headers())
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["cycle_key"] == "legacy-cycle"
    assert "slice_key" not in body
