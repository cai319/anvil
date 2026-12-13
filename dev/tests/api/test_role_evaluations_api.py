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


async def test_terminated_task_reads_as_not_eligible(client):
    """Human termination is not a completion: no score is shown."""
    _seed_task(client.app, task_status="closed", completion_status="closed")
    conn = db.open_conn(client.app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO audit (role_slug, task_id, action, payload_json, "
            "created_at) VALUES ('human','T-EVAL','cancel','{}',?)",
            ("2026-12-12T00:01:00+00:00",))
        conn.commit()
    finally:
        conn.close()

    response = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=auth_headers("human"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["eligible"] is False
    assert data["count"] == 0
    assert data["evaluations"] == []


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


# ---------------------------------------------------------------------------
# REE-READ-2 / REE-READ-4: read-only role aggregate (ticket 07)
# ---------------------------------------------------------------------------

def _role(conn, slug: str, display_name: str | None = None) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO roles (slug, display_name, home_path, "
        "definition_json, created_at, updated_at) VALUES (?,?,?,'{}',?,?)",
        (slug, display_name or slug, f"agents/{slug}/",
         "2026-12-12T00:00:00+00:00", "2026-12-12T00:00:00+00:00"))


def _evaluation(conn, eid: str, *, role: str = "pm", status: str = "scored",
                score: float | None = 4.0, confidence: float = 0.8,
                policy_kind: str = "executor", task_id: str = "T-EVAL",
                created_at: str = "2026-12-12T00:00:01+00:00") -> None:
    conn.execute(
        "INSERT INTO role_evaluations (id, task_id, role_slug, completion_key, "
        "completion_status, policy_kind, policy_version, status, system_score, "
        "system_confidence, breakdown_json, evidence_json, created_at) "
        "VALUES (?,?,?,?,?,?,'ree-v1',?,?,?,?,?,?)",
        (eid, task_id, role, f"done:{eid}", "done", policy_kind, status, score,
         confidence, json.dumps({"policy_kind": policy_kind}), "{}",
         created_at))


def _annotation(conn, aid: str, evaluation_id: str, *, kind: str,
                score: int | None = None, comment: str | None = None,
                created_at: str = "2026-12-12T01:00:00+00:00") -> None:
    conn.execute(
        "INSERT INTO role_evaluation_annotations (id, evaluation_id, rater, "
        "kind, score, comment, supersedes_id, created_at) "
        "VALUES (?,?,'human',?,?,?,NULL,?)",
        (aid, evaluation_id, kind, score, comment, created_at))


def _seed_aggregate(app, role: str = "pm") -> None:
    conn = db.open_conn(app.state.db_path)
    try:
        _role(conn, role)
        _evaluation(conn, f"AG-1-{role}", role=role, score=4.2,
                    confidence=0.9, task_id="T-A")
        _evaluation(conn, f"AG-2-{role}", role=role, score=3.8,
                    confidence=0.3, task_id="T-B")
        _evaluation(conn, f"AG-3-{role}", role=role, score=2.2,
                    confidence=0.8, policy_kind="planner", task_id="T-C")
        _evaluation(conn, f"AG-4-{role}", role=role, status="insufficient_evidence",
                    score=None, confidence=0.0, task_id="T-D")
        _evaluation(conn, f"AG-5-{role}", role=role, score=5.0,
                    confidence=0.8, task_id="T-E")
        # An earlier skipped annotation is superseded by the later adjusted one;
        # the read model must take the latest annotation per rater.
        _annotation(conn, f"AN-OLD-{role}", f"AG-2-{role}", kind="skipped",
                    created_at="2026-12-12T01:00:00+00:00")
        _annotation(conn, f"AN-ACC-{role}", f"AG-1-{role}", kind="accepted",
                    created_at="2026-12-12T02:00:00+00:00")
        _annotation(conn, f"AN-ADJ-{role}", f"AG-2-{role}", kind="adjusted",
                    score=2, comment="too slow",
                    created_at="2026-12-12T03:00:00+00:00")
        conn.commit()
    finally:
        conn.close()


async def test_human_reads_role_aggregate(client):
    _seed_aggregate(client.app)
    response = await client.get(
        f"{API}/roles/pm/evaluations", headers=auth_headers("human"))
    assert response.status_code == 200, response.text
    data = response.json()

    assert data["role_slug"] == "pm"
    assert data["n"] == 5
    assert data["scored"] == 4
    assert data["insufficient"] == 1
    assert data["insufficient_sample"] is False
    assert data["mean"] == pytest.approx(3.8)
    # REE-READ-4: the aggregate never carries per-task human comments.
    assert "too slow" not in response.text
    # The aggregation algorithm (median/distribution/trend/by_policy_kind/
    # override rate) is owned by the service test
    # ``test_for_role_aggregate_algorithm``; this API test owns the HTTP shape.


async def test_role_token_reads_own_aggregate_only(client):
    _seed_aggregate(client.app, "pm")
    _seed_aggregate(client.app, "dev")

    headers = _session(client.app, "pm", "token-pm-aggregate")
    own = await client.get(f"{API}/roles/pm/evaluations", headers=headers)
    assert own.status_code == 200, own.text
    assert own.json()["role_slug"] == "pm"
    assert own.json()["n"] == 5
    assert "too slow" not in own.text

    other = await client.get(f"{API}/roles/dev/evaluations", headers=headers)
    assert other.status_code == 403, other.text


async def test_role_aggregate_marks_insufficient_sample(client):
    conn = db.open_conn(client.app.state.db_path)
    try:
        _role(conn, "dev")
        _evaluation(conn, "SM-1", role="dev", score=3.0)
        _evaluation(conn, "SM-2", role="dev", score=4.0)
        conn.commit()
    finally:
        conn.close()

    response = await client.get(
        f"{API}/roles/dev/evaluations", headers=auth_headers("human"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["n"] == 2
    assert data["insufficient_sample"] is True
    assert data["mean"] == pytest.approx(3.5)
    assert data["human_override"] is None


async def test_role_aggregate_since_until_filters(client):
    conn = db.open_conn(client.app.state.db_path)
    try:
        _role(conn, "pm")
        _evaluation(conn, "F-1", score=2.0,
                    created_at="2026-12-01T00:00:00+00:00")
        _evaluation(conn, "F-2", score=4.0,
                    created_at="2026-12-10T00:00:00+00:00")
        _evaluation(conn, "F-3", score=5.0,
                    created_at="2026-12-20T00:00:00+00:00")
        conn.commit()
    finally:
        conn.close()

    response = await client.get(
        f"{API}/roles/pm/evaluations?since=2026-12-05&until=2026-12-15",
        headers=auth_headers("human"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["n"] == 1
    assert data["mean"] == pytest.approx(4.0)


async def test_role_aggregate_missing_role_returns_404(client):
    response = await client.get(
        f"{API}/roles/nope/evaluations", headers=auth_headers("human"))
    assert response.status_code == 404, response.text


async def test_role_aggregate_ui_flag_is_exposed(client, monkeypatch):
    _seed_aggregate(client.app)
    monkeypatch.setattr(config, "ROLE_EVALUATION_UI", False)
    response = await client.get(
        f"{API}/roles/pm/evaluations", headers=auth_headers("human"))
    assert response.json()["ui_enabled"] is False

    monkeypatch.setattr(config, "ROLE_EVALUATION_UI", True)
    response = await client.get(
        f"{API}/roles/pm/evaluations", headers=auth_headers("human"))
    assert response.json()["ui_enabled"] is True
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
    # Append-only persistence and score immutability are owned by the service
    # test ``test_annotations_are_append_only_and_read_model_takes_latest``.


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
    # No-write-on-invalid is owned by the service test.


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


async def test_role_token_does_not_receive_task_human_calibration(client):
    """REE-READ-4 / invariant 12: agent tokens get system scores only."""
    _seed_task(client.app, assignee="pm")
    conn = db.open_conn(client.app.state.db_path)
    try:
        _annotation(conn, "AN-SECRET", "EV-1", kind="adjusted", score=2,
                    comment="secret comment")
        conn.commit()
    finally:
        conn.close()

    headers = _session(client.app, "pm", "token-pm-task-comments")
    response = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=headers)
    assert response.status_code == 200, response.text
    by_role = {e["role_slug"]: e for e in response.json()["evaluations"]}
    assert by_role["pm"]["system_score"] == 4.2
    assert by_role["pm"]["human_annotation"] is None
    assert by_role["pm"]["human_score"] is None
    assert by_role["pm"]["delta"] is None
    assert "secret comment" not in response.text

    # The human keeps the full read model.
    human = await client.get(
        f"{API}/tasks/T-EVAL/evaluations", headers=auth_headers("human"))
    human_pm = {e["role_slug"]: e for e in human.json()["evaluations"]}["pm"]
    assert human_pm["human_annotation"]["comment"] == "secret comment"
    assert human_pm["human_score"] == 2


async def test_annotation_gate_is_human_only_not_ui(client, monkeypatch):
    """ROLE_EVALUATION_UI is display-only; only HUMAN gates calibration writes."""
    monkeypatch.setattr(config, "ROLE_EVALUATION_UI", False)
    _seed_task(client.app)
    response = await client.post(
        f"{API}/evaluations/EV-1/annotations",
        json={"kind": "accepted"}, headers=auth_headers("human"))
    assert response.status_code == 201, response.text
