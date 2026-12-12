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


@pytest.fixture(autouse=True)
def _enable_human_calibration(client, monkeypatch):
    # Depend on `client`: app startup applies feature defaults to config, so
    # the override must land after the app (and its feature flags) exist.
    monkeypatch.setattr(config, "ROLE_EVALUATION_HUMAN", True)


def _seed_task(app, tid: str = "T-EVAL", *, assignee: str = "pm",
               task_status: str = "done", completion_status: str = "done",
               policy_kind: str = "executor") -> None:
    conn = db.open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, title, status, assignee, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?)",
            (tid, tid, task_status, assignee,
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
                (eid, tid, role, f"{completion_status}:1", completion_status,
                 policy_kind, status, score, confidence,
                 json.dumps(breakdown), json.dumps(evidence),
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


# ---- human calibration annotations (ticket 08) ---------------------------


async def test_human_calibration_flag_off_returns_404(client, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_HUMAN", False)
    _seed_task(client.app)
    response = await client.post(
        f"{API}/evaluations/EV-1/annotations",
        json={"kind": "accepted"}, headers=auth_headers("human"))
    assert response.status_code == 404, response.text


async def test_human_accepts_system_score(client):
    _seed_task(client.app)
    headers = auth_headers("human")
    response = await client.post(
        f"{API}/evaluations/EV-1/annotations",
        json={"kind": "accepted", "comment": "looks right"}, headers=headers)
    assert response.status_code == 201, response.text
    annotation = response.json()
    assert annotation["evaluation_id"] == "EV-1"
    assert annotation["kind"] == "accepted"
    assert annotation["score"] == 4.2
    assert annotation["rater"] == "human"
    assert annotation["comment"] == "looks right"

    read = await client.get(f"{API}/tasks/T-EVAL/evaluations", headers=headers)
    by_role = {e["role_slug"]: e for e in read.json()["evaluations"]}
    assert by_role["pm"]["system_score"] == 4.2
    assert by_role["pm"]["human_annotation"]["id"] == annotation["id"]
    assert by_role["pm"]["human_score"] == 4.2
    assert by_role["pm"]["delta"] == 0.0

    # Calibration is not a HITL gate and does not move the task.
    todos = await client.get(f"{API}/human-todos", headers=headers)
    assert todos.json()["count"] == 0
    task = await client.get(f"{API}/tasks/T-EVAL", headers=headers)
    assert task.json()["status"] == "done"


async def test_human_adjusted_then_skipped_reads_latest(client):
    _seed_task(client.app)
    headers = auth_headers("human")
    adjusted = await client.post(
        f"{API}/evaluations/EV-1/annotations",
        json={"kind": "adjusted", "score": 3}, headers=headers)
    assert adjusted.status_code == 201, adjusted.text
    assert adjusted.json()["score"] == 3

    read = await client.get(f"{API}/tasks/T-EVAL/evaluations", headers=headers)
    by_role = {e["role_slug"]: e for e in read.json()["evaluations"]}
    assert by_role["pm"]["human_score"] == 3
    assert by_role["pm"]["delta"] == -1.2

    skipped = await client.post(
        f"{API}/evaluations/EV-1/annotations",
        json={"kind": "skipped", "score": 5}, headers=headers)
    assert skipped.status_code == 201, skipped.text
    assert skipped.json()["score"] is None

    read = await client.get(f"{API}/tasks/T-EVAL/evaluations", headers=headers)
    by_role = {e["role_slug"]: e for e in read.json()["evaluations"]}
    assert by_role["pm"]["human_annotation"]["id"] == skipped.json()["id"]
    assert by_role["pm"]["human_score"] is None
    assert by_role["pm"]["delta"] is None

    conn = db.open_conn(client.app.state.db_path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 2
        assert conn.execute(
            "SELECT system_score FROM role_evaluations WHERE id='EV-1'"
        ).fetchone()[0] == 4.2
    finally:
        conn.close()


@pytest.mark.parametrize("payload", [
    {"kind": "rejected"},
    {"kind": "adjusted"},
    {"kind": "adjusted", "score": 0},
    {"kind": "adjusted", "score": 6},
    {"kind": "adjusted", "score": 4.5},
    {"kind": "accepted", "comment": "x" * 2001},
    {"kind": "accepted", "comment": 123},
])
async def test_invalid_annotation_is_422(client, payload):
    _seed_task(client.app)
    response = await client.post(
        f"{API}/evaluations/EV-1/annotations", json=payload,
        headers=auth_headers("human"))
    assert response.status_code == 422, response.text
    conn = db.open_conn(client.app.state.db_path)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM role_evaluation_annotations").fetchone()[0] == 0
    finally:
        conn.close()


async def test_closed_evaluation_rejects_annotation(client):
    _seed_task(client.app, task_status="closed", completion_status="closed")
    response = await client.post(
        f"{API}/evaluations/EV-1/annotations", json={"kind": "accepted"},
        headers=auth_headers("human"))
    assert response.status_code == 422, response.text


async def test_agent_token_cannot_annotate(client):
    _seed_task(client.app)
    headers = _session(client.app, "pm", "token-agent-annotation")
    response = await client.post(
        f"{API}/evaluations/EV-1/annotations", json={"kind": "accepted"},
        headers=headers)
    assert response.status_code == 403, response.text


async def test_unknown_evaluation_returns_404(client):
    response = await client.post(
        f"{API}/evaluations/EV-NOPE/annotations", json={"kind": "accepted"},
        headers=auth_headers("human"))
    assert response.status_code == 404, response.text
