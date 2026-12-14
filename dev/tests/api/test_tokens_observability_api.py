"""GET /tokens additive attribution views (#360): breakdown / top_runs / metrics."""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from anvil.db import open_conn
from anvil.util import now_iso
from tests.conftest import API, human_headers

_DEFAULT_KEYS = {
    "scope", "input_tokens", "output_tokens", "total_tokens",
    "cache_read_tokens", "cache_creation_tokens", "today_total_tokens",
    "reset_at", "by_role", "by_day",
}


def _seed(app) -> None:
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, origin, stage) "
            "VALUES ('r-big','pm','T1','failed','daily_review','reply')")
        conn.execute(
            "INSERT INTO runs (id, role_slug, task_id, status, origin, stage) "
            "VALUES ('r-small','developer','T1','completed','step',NULL)")
        for role, run_id, inp, cache_read in (
                ("pm", "r-big", 100, 900),
                ("developer", "r-small", 20, 10)):
            conn.execute(
                "INSERT INTO token_usage (role_slug, task_id, run_id, input_tokens, "
                "output_tokens, cache_read_tokens, cache_creation_tokens, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (role, "T1", run_id, inp, 5, cache_read, 0, now_iso()))
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_tokens_default_shape_unchanged(client, app):
    _seed(app)
    r = await client.get(f"{API}/tokens", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == _DEFAULT_KEYS


@pytest.mark.asyncio
async def test_tokens_breakdown_is_additive(client, app):
    _seed(app)
    r = await client.get(f"{API}/tokens?breakdown=origin", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == _DEFAULT_KEYS | {"breakdown"}
    groups = {g["origin"]: g for g in body["breakdown"]["groups"]}
    assert groups["daily_review"]["cache_read_tokens"] == 900
    assert groups["step"]["total_tokens"] == 35


@pytest.mark.asyncio
async def test_tokens_top_runs_sorted_by_cache_read(client, app):
    _seed(app)
    r = await client.get(f"{API}/tokens?top_runs=1", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == _DEFAULT_KEYS | {"top_runs"}
    assert [x["run_id"] for x in body["top_runs"]] == ["r-big"]
    assert body["top_runs"][0]["origin"] == "daily_review"


@pytest.mark.asyncio
async def test_tokens_metrics_placeholder_fields(client, app):
    _seed(app)
    r = await client.get(f"{API}/tokens?metrics=1", headers=human_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == _DEFAULT_KEYS | {"metrics"}
    assert body["metrics"]["cache_hit_rate"] == round(910 / 1030, 4)
    assert body["metrics"]["per_wake_context"]["avg_tokens"] is None
    assert body["metrics"]["duplicate_injection"]["available"] is False


@pytest.mark.asyncio
async def test_tokens_rejects_bad_breakdown(client, app):
    r = await client.get(f"{API}/tokens?breakdown=task", headers=human_headers())
    assert r.status_code == 422
