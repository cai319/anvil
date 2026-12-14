"""P1 RSI API tests: observations / trigger / retro + role self boundary."""
from __future__ import annotations

import json

import pytest

from anvil import config
from anvil.db import open_conn
from anvil.services import eval_suite, proposals, role_eval, role_space, rsi


@pytest.fixture(autouse=True)
def _rsi_enabled(app, monkeypatch):
    # create_app applies feature overrides; set the flag after app construction.
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)
    # Ticket #333: role snapshot publishing is a Strategy publishing entry.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
from anvil.util import now_iso
from tests.conftest import (
    API, app_factory, auth_headers, human_headers, role_payload, runtime_payload,
)


@pytest.fixture
def app(tmp_path, monkeypatch):
    data = tmp_path / "data"
    agents = data / "agents"
    repos = data / "repos"
    runtimes = data / "runtimes"
    for d in (agents, repos, runtimes):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "AGENTS_DIR", agents)
    monkeypatch.setattr(config, "REPOS_DIR", repos)
    monkeypatch.setattr(config, "USER_RUNTIMES_DIR", runtimes)
    return app_factory.create_app(
        {"db_url": f"sqlite+aiosqlite:///{tmp_path}/test.db", "test_auth": True}
    )


async def _seed(client, app):
    await client.post(f"{API}/runtimes", json=runtime_payload(executable_path="/bin/echo"),
                      headers=auth_headers())
    await client.post(f"{API}/roles", json=role_payload(), headers=auth_headers())
    conn = open_conn(app.state.db_path)
    try:
        row = conn.execute(
            "SELECT definition_json FROM roles WHERE slug='qa-role'").fetchone()
        definition = json.loads(row["definition_json"] or "{}")
        definition["rsi"] = {"enabled": True}
        conn.execute("UPDATE roles SET definition_json=? WHERE slug='qa-role'",
                     (json.dumps(definition),))
        conn.execute(
            "INSERT INTO tasks (id, title, type, status, assignee, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?,?)",
            ("T-RSI-API", "API 观测", "feature", "done", "qa-role",
             now_iso(), now_iso()))
        conn.execute(
            "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
            "VALUES (?,?,?)", ("T-RSI-API", "qa-role", now_iso()))
        conn.execute(
            "INSERT INTO task_role_claims (task_id, role_slug, status, updated_at) "
            "VALUES (?,?,?,?)", ("T-RSI-API", "qa-role", "approved", now_iso()))
        conn.commit()
    finally:
        conn.close()


async def test_observations_trigger_and_retro(client, app):
    await _seed(client, app)
    obs = await client.get(f"{API}/rsi/roles/qa-role/observations",
                           headers=auth_headers("qa-role"))
    assert obs.status_code == 200
    assert obs.json()["count"] == 0
    retro = await client.post(
        f"{API}/rsi/roles/qa-role/retro",
        json={"task_id": "T-RSI-API", "content": "复盘：先跑验收"},
        headers=auth_headers("qa-role"))
    assert retro.status_code == 200
    assert retro.json()["event_id"]
    obs = await client.get(f"{API}/rsi/roles/qa-role/observations",
                           headers=auth_headers("qa-role"))
    assert obs.status_code == 200
    trig = await client.get(f"{API}/rsi/roles/qa-role/trigger",
                            headers=auth_headers("qa-role"))
    assert trig.status_code == 200
    assert "due" in trig.json()
    # Human can read. Agent-role 403 is covered by the real-session security
    # suite; ANVIL_TEST_AUTH deliberately bypasses object-level auth here.
    assert (await client.get(f"{API}/rsi/roles/qa-role/observations",
                             headers=human_headers())).status_code == 200
    suite = await client.get(f"{API}/rsi/suite/status", headers=human_headers())
    assert suite.status_code == 200
    assert "suites" in suite.json()
    evals = await client.get(f"{API}/rsi/roles/qa-role/evaluations",
                             headers=human_headers())
    assert evals.status_code == 200
    assert evals.json()["items"] == []


async def test_ensure_baseline_endpoint_is_idempotent(client, app):
    await _seed(client, app)
    first = await client.post(f"{API}/roles/qa-role/versions/baseline",
                              headers=human_headers())
    assert first.status_code == 200
    assert first.json()["status"] == "active"
    assert first.json()["source"] == "baseline"
    again = await client.post(f"{API}/roles/qa-role/versions/baseline",
                              headers=human_headers())
    assert again.status_code == 200
    assert again.json()["version"] == first.json()["version"]


async def test_version_diff_preview(client, app):
    await _seed(client, app)
    conn = open_conn(app.state.db_path)
    try:
        version = role_space.snapshot(
            conn, "qa-role", kind="evolution", source="baseline",
            status="active")
    finally:
        conn.close()
    resp = await client.get(
        f"{API}/roles/qa-role/versions/{version['version']}/diff",
        headers=human_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["target_version"] == version["version"]
    assert body["target_kind"] == "evolution"
    assert body["current"] is None
    assert body["retrieval"] == {"will_index_on_publish": True}
    assert body["will_capture"] is True
    assert {f["status"] for f in body["files"]} <= {"added"}


async def test_enqueue_evaluation_creates_queued_run(client, app):
    await _seed(client, app)
    conn = open_conn(app.state.db_path)
    try:
        baseline = role_space.snapshot(
            conn, "qa-role", kind="evolution", source="baseline",
            status="active")
        candidate = role_space.snapshot(
            conn, "qa-role", kind="evolution", source="rsi_candidate",
            status="candidate", force=True)
    finally:
        conn.close()
    resp = await client.post(
        f"{API}/rsi/roles/qa-role/evaluations",
        json={"suite_id": "s1", "candidate_version": candidate["version"]},
        headers=human_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "queued"
    assert body["baseline_version"] == baseline["version"]
    conn = open_conn(app.state.db_path)
    try:
        run = role_eval.get_run(conn, body["run_id"])
        assert run["status"] == "queued"
        assert run["request"]["noise_floor"] == 0.10
    finally:
        conn.close()
    bad = await client.post(
        f"{API}/rsi/roles/qa-role/evaluations",
        json={"suite_id": "s1", "candidate_version": candidate["version"],
              "candidate_id": "P-x"},
        headers=human_headers())
    assert bad.status_code == 422


async def test_rsi_status_surface(client, app):
    await _seed(client, app)
    resp = await client.get(f"{API}/rsi/roles/qa-role/status",
                            headers=auth_headers("qa-role"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["role"] == "qa-role"
    assert body["role_enabled"] is True
    assert body["health"] in {"idle", "ok", "degraded"}
    assert body["counts"]["started"] == 0
    assert body["cycles"] == []
    assert "next_due" in body


def _suite_item(i: int, split: str, family: str) -> dict:
    return {
        "item_id": f"api-{split}-{i}", "split": split, "family": family,
        "knowledge_should_fire": family != "negative_transfer",
        "prompt": {"task_title": f"t{i}"},
        "verifier": {"checks": [{"id": "c", "cmd": "true",
                                 "expect_exit": 0, "weight": 1}]},
    }


async def test_suite_freeze_api_labels_smoke_and_returns_digest(client, app):
    eval_suite.create_suite("smoke-api")
    for i in range(8):
        eval_suite.add_item("smoke-api", _suite_item(i, "held_in", f"fam-{i}"))
    for i in range(8):
        eval_suite.add_item(
            "smoke-api", _suite_item(100 + i, "held_out", f"fam-{100 + i}"))
    resp = await client.post(
        f"{API}/rsi/suite/freeze", params={"suite_id": "smoke-api"},
        headers=human_headers())
    assert resp.status_code == 200
    assert resp.json()["digest"].startswith("sha256:")
    status = await client.get(f"{API}/rsi/suite/status", headers=human_headers())
    entry = next(x for x in status.json()["suites"]
                 if x["suite_id"] == "smoke-api")
    assert entry["gate"] == "smoke"
    assert entry["qualified"] is False
    assert entry["shadow_only"] is True


async def test_suite_freeze_api_rejects_unqualified_promotion_suite(client, app):
    eval_suite.create_suite(
        "promo-api", gate="promotion", primary_metric="human_rework",
        guardrails={"max_cost_ratio": 1.5})
    for i in range(8):
        eval_suite.add_item("promo-api", _suite_item(i, "held_in", "success"))
    for i in range(8):
        eval_suite.add_item(
            "promo-api", _suite_item(100 + i, "held_out", "negative_transfer"))
    resp = await client.post(
        f"{API}/rsi/suite/freeze", params={"suite_id": "promo-api"},
        headers=human_headers())
    assert resp.status_code == 422
    assert "famil" in resp.json()["detail"]


async def test_approve_rejects_stale_baseline_with_409(client, app):
    """#342: the human approval endpoint rejects an approval bound to an old
    baseline; re-evaluating against the new baseline makes it applyable."""
    await _seed(client, app)
    conn = open_conn(app.state.db_path)
    try:
        baseline = role_space.snapshot(
            conn, "qa-role", kind="evolution", source="baseline",
            status="active")
        cand = proposals.create_candidate(
            conn, "qa-role", cycle_id="C-1",
            edits=[{
                "operator": "append_principle", "tier": "human_approval",
                "target": "principles", "content_md": "提交前必须跑验收。",
                "portrait_refs": ["responsibilities[0]"],
                "diagnosis_ref": "verification_discipline",
                "predicted_effect": {"dimension": "verification_discipline"}}],
            tier="human_approval", base_version=baseline["version"])
        cand_ver = rsi.candidate_version_snapshot(conn, cand["id"])
    finally:
        conn.close()

    families = ("success", "failure", "rework", "handoff")
    eval_suite.create_suite(
        "api-bind", gate="promotion",
        primary_metric="first_pass_acceptance",
        guardrails={"max_cost_ratio": 1.5})
    for i in range(8):
        eval_suite.add_item(
            "api-bind", _suite_item(i, "held_in", families[i % 4]))
    for i in range(8):
        eval_suite.add_item(
            "api-bind", _suite_item(100 + i, "held_out", "negative_transfer"))
    eval_suite.freeze("api-bind")

    def _replay(item: dict, version: int) -> dict:
        gain = 0.10 if version == cand_ver["version"] else 0.0
        return {"score": 0.5 + gain, "tokens": 100}

    conn = open_conn(app.state.db_path)
    try:
        report = role_eval.evaluate(
            conn, role_slug="qa-role", suite_id="api-bind",
            candidate_version=cand_ver["version"],
            baseline_version=baseline["version"],
            candidate_id=cand["id"], replay_fn=_replay,
            noise_floor=0.02, minimum_effect=0.05)
        assert report["verdict"] == "promote"
        home = config.AGENTS_DIR / "qa-role"
        home.mkdir(parents=True, exist_ok=True)
        (home / "PRINCIPLES.md").write_text("准则 B\n", encoding="utf-8")
        role_space.publish(conn, "qa-role", actor="human")
        new_baseline = role_space.baseline_snapshot(conn, "qa-role")
    finally:
        conn.close()

    stale = await client.post(
        f"{API}/rsi/candidates/{cand['id']}/approve",
        headers=human_headers())
    assert stale.status_code == 409

    conn = open_conn(app.state.db_path)
    try:
        fresh = role_eval.evaluate(
            conn, role_slug="qa-role", suite_id="api-bind",
            candidate_version=cand_ver["version"],
            baseline_version=new_baseline["version"],
            candidate_id=cand["id"], replay_fn=_replay,
            noise_floor=0.02, minimum_effect=0.05)
        assert fresh["verdict"] == "promote"
    finally:
        conn.close()

    ok = await client.post(
        f"{API}/rsi/candidates/{cand['id']}/approve",
        headers=human_headers())
    assert ok.status_code == 200
