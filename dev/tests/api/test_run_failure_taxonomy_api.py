"""#301: run read model exposes canonical failure class + log-tail reference."""
from __future__ import annotations

import json
import sqlite3

import pytest

from tests.conftest import API, auth_headers

pytestmark = pytest.mark.usefixtures("client")


def _seed_run(app, tmp_path):
    log = tmp_path / "run-R-TAX.log"
    log.write_text("429 Too Many Requests: daily token quota exhausted (TPD)\n",
                   encoding="utf-8")
    ref = {"kind": "run_log", "run_id": "R-TAX", "log_path": str(log),
           "offset": 0, "bytes": log.stat().st_size,
           "total_bytes": log.stat().st_size, "url": "/runs/R-TAX/log"}
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at, "
            "ended_at, failure_class, failure_log_tail_ref) "
            "VALUES ('R-TAX','qa-role',NULL,'failed','2026-01-01T00:00:00+00:00',"
            "'2026-01-01T00:01:00+00:00','quota_exhausted',?)",
            (json.dumps(ref),))
        conn.commit()
    finally:
        conn.close()
    return ref


async def test_run_detail_exposes_failure_class_and_log_tail_ref(client, app, tmp_path):
    ref = _seed_run(app, tmp_path)
    resp = await client.get(f"{API}/runs/R-TAX", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["failure_class"] == "quota_exhausted"
    assert body["failure_log_tail_ref"] == ref


async def test_run_list_exposes_log_tail_ref(client, app, tmp_path):
    ref = _seed_run(app, tmp_path)
    resp = await client.get(f"{API}/runs?role_slug=qa-role", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    row = next(r for r in resp.json() if r["id"] == "R-TAX")
    assert row["failure_class"] == "quota_exhausted"
    assert row["failure_log_tail_ref"] == ref


async def test_run_without_ref_exposes_null(client, app):
    conn = sqlite3.connect(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, started_at) "
            "VALUES ('R-PLAIN','qa-role',NULL,'running','2026-01-01T00:00:00+00:00')")
        conn.commit()
    finally:
        conn.close()
    resp = await client.get(f"{API}/runs/R-PLAIN", headers=auth_headers())
    assert resp.status_code == 200, resp.text
    assert resp.json()["failure_log_tail_ref"] is None
