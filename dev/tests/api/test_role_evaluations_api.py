"""REE-READ: task evaluation read API (ticket 03).

Human and task-participant roles can read the shadow system score; a role that
is not part of the task gets 403. The response exposes system score,
confidence, policy kind, breakdown, evidence and ``insufficient_evidence``.
"""
from __future__ import annotations

import json

import pytest

from anvil import config, db
from tests.api.conftest import agent_headers
from tests.conftest import API, auth_headers, role_payload, runtime_payload

pytestmark = pytest.mark.usefixtures("client")


def _seed_task(app, tid: str = "T-EVAL", *, assignee: str = "pm",
               policy_kind: str = "executor") -> None:
    conn = db.open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, assignee, created_at, "
            "updated_at) VALUES (?,?,'done',?,?,?)",
            (tid, tid, assignee,
             "2026-12-12T00:00:00+00:00", "2026-12-12T00:00:00+00:00"))
        rows = [
            ("EV-1", "pm", "scored", 4.2, 0.4,
             {"policy_version": "ree-v1", "dimensions": [
                 {"dimension": "own_step_acceptance", "weight": 0.35,
                  "normalized": 1.0, "contribution": 0.35}]},
             {"workflow_id": "W1", "owned_steps": ["S1"]}, policy_kind),
            ("EV-2", "dev", "insufficient_evidence", None, 0.0,
             {"insufficient_reasons": ["no_owned_steps"]},
             {"owned_steps": []}, "executor"),
            ("EV-3", "cindy", "scored", 3.8, 0.5,
             {"policy_kind": "planner", "policy_version": "ree-v1",
              "dimensions": [
                  {"dimension": "final_plan_acceptance", "weight": 0.30,
                   "normalized": 0.7, "contribution": 0.21}]},
             {"planner_evidence": {"draft_id": "D1"}}, "planner"),
        ]
        for (eid, role, status, score, confidence, breakdown, evidence,
             policy_kind) in rows:
            conn.execute(
                "INSERT INTO role_evaluations (id, task_id, role_slug, "
                "completion_key, completion_status, policy_kind, "
                "policy_version, status, system_score, system_confidence, "
                "breakdown_json, evidence_json, created_at) "
                "VALUES (?,?,?,?,?,?,'ree-v1',?,?,?,?,?,?)",
                (eid, tid, role, "done:1", "done", policy_kind, status, score,
                 confidence, json.dumps(breakdown), json.dumps(evidence),
                 "2026-12-12T00:00:01+00:00"))
        conn.commit()
    finally:
        conn.close()


def _session(app, role: str, token: str) -> dict:
    return agent_headers(app, role, token)


async def test_human_reads_system_score_breakdown_evidence(client):
    _seed_task(client.app)
    response = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=auth_headers("human"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["task_id"] == "T-EVAL"
    by_role = {e["role_slug"]: e for e in data["evaluations"]}
    assert by_role["pm"]["system_score"] == 4.2
    assert by_role["pm"]["system_confidence"] == pytest.approx(0.4)
    assert by_role["pm"]["policy_kind"] == "executor"
    assert by_role["pm"]["policy_version"] == "ree-v1"
    assert by_role["pm"]["breakdown"]["dimensions"][0]["dimension"] == (
        "own_step_acceptance")
    assert by_role["pm"]["evidence"]["workflow_id"] == "W1"
    assert by_role["pm"]["insufficient_evidence"] is False
    assert by_role["dev"]["status"] == "insufficient_evidence"
    assert by_role["dev"]["insufficient_evidence"] is True
    assert by_role["dev"]["system_score"] is None
    # The planner policy kind is exposed unchanged through the read API.
    assert by_role["cindy"]["policy_kind"] == "planner"
    assert by_role["cindy"]["breakdown"]["policy_kind"] == "planner"
    assert by_role["cindy"]["breakdown"]["dimensions"][0]["dimension"] == (
        "final_plan_acceptance")


async def test_aggregation_policy_kind_is_exposed(client):
    _seed_task(client.app, tid="T-AGG", assignee="pm",
               policy_kind="aggregation")
    response = await client.get(
        f"{API}/tasks/T-AGG/evaluations", headers=auth_headers("human"))
    assert response.status_code == 200, response.text
    by_role = {e["role_slug"]: e for e in response.json()["evaluations"]}
    evaluation = by_role["pm"]
    assert evaluation["policy_kind"] == "aggregation"
    assert evaluation["system_score"] == 4.2


async def test_task_participating_role_can_read(client):
    _seed_task(client.app, assignee="pm")
    headers = _session(client.app, "pm", "token-pm-eval")
    response = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=headers)
    assert response.status_code == 200, response.text


async def test_outsider_role_is_forbidden(client):
    _seed_task(client.app, assignee="pm")
    headers = _session(client.app, "outsider", "token-outsider-eval")
    response = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=headers)
    assert response.status_code == 403, response.text


async def test_missing_task_returns_404(client):
    response = await client.get(
        f"{API}/tasks/T-NOPE/evaluations", headers=auth_headers("human"))
    assert response.status_code == 404, response.text


async def test_feature_flag_reflects_config(client, monkeypatch):
    _seed_task(client.app)
    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", False)
    response = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=auth_headers("human"))
    assert response.status_code == 200, response.text
    # Shadow rollback keeps historical rows readable.
    assert response.json()["enabled"] is False
    assert len(response.json()["evaluations"]) == 3

    monkeypatch.setattr(config, "ROLE_EVALUATION_ENABLED", True)
    response = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=auth_headers("human"))
    assert response.json()["enabled"] is True
