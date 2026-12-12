"""REE-SHADOW-4 / REE-BOUNDARY / REE-READ: RSI evidence integration (ticket 11).

``ROLE_EVALUATION_RSI_EVIDENCE`` (default off) adds a redacted evaluation block
to ``rsi_episodes.build_evidence`` and ``rsi.status`` / ``rsi show``. The block
carries aggregate system scores plus recent task-level system policy/score/
confidence; it never carries per-task human comments, rater identity, or raw
annotation text. Decision surfaces (soak / promotion / rollback / readiness)
must stay independent of ``role_evaluations``.
"""
from __future__ import annotations

import inspect
import json

import pytest

from anvil import config, db
from anvil.services import (
    features,
    role_evaluation,
    roles,
    rsi,
    rsi_episodes,
    task_readiness,
)
from tests.conftest import API, auth_headers

NOW = "2026-12-12T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _rsi_enabled(monkeypatch):
    monkeypatch.setattr(config, "ROLE_RSI_ENABLED", True)


def _role(conn, slug: str = "evo") -> None:
    roles.create(conn, slug=slug, display_name=slug,
                 definition={"rsi": {"enabled": True}})


def _evaluation(conn, eid: str, *, role: str = "evo", task_id: str = "T-1",
                score: float | None = 4.0, confidence: float = 0.8,
                policy_kind: str = "executor", status: str = "scored",
                completion_status: str = "done",
                created_at: str = NOW) -> None:
    conn.execute(
        "INSERT INTO role_evaluations (id, task_id, role_slug, completion_key, "
        "completion_status, policy_kind, policy_version, status, system_score, "
        "system_confidence, breakdown_json, evidence_json, created_at) "
        "VALUES (?,?,?,?,?,?,'ree-v1',?,?,?,'{}','{}',?)",
        (eid, task_id, role, f"{completion_status}:{eid}", completion_status,
         policy_kind, status, score, confidence, created_at))


def _annotation(conn, aid: str, evaluation_id: str, *, kind: str,
                score: int | None = None, comment: str | None = None,
                created_at: str = NOW) -> None:
    conn.execute(
        "INSERT INTO role_evaluation_annotations (id, evaluation_id, rater, "
        "kind, score, comment, supersedes_id, created_at) "
        "VALUES (?,?,'human',?,?,?,NULL,?)",
        (aid, evaluation_id, kind, score, comment, created_at))


def _seed_aggregate(conn, role: str = "evo") -> None:
    _role(conn, role)
    _evaluation(conn, "EV-1", role=role, task_id="T-1", score=4.0,
                confidence=0.8, created_at="2026-12-12T00:00:01+00:00")
    _evaluation(conn, "EV-2", role=role, task_id="T-2", score=3.0,
                confidence=0.3, created_at="2026-12-12T00:00:02+00:00")
    _evaluation(conn, "EV-3", role=role, task_id="T-3", score=2.0,
                confidence=0.5, policy_kind="planner",
                created_at="2026-12-12T00:00:03+00:00")
    _evaluation(conn, "EV-4", role=role, task_id="T-4", status="insufficient_evidence",
                score=None, confidence=0.0,
                created_at="2026-12-12T00:00:04+00:00")
    _annotation(conn, "AN-1", "EV-1", kind="accepted",
                created_at="2026-12-12T00:01:00+00:00")
    _annotation(conn, "AN-2", "EV-2", kind="adjusted", score=2,
                comment="too slow", created_at="2026-12-12T00:02:00+00:00")
    conn.commit()


def _all_keys(value) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(str(key))
            keys |= _all_keys(item)
    elif isinstance(value, list):
        for item in value:
            keys |= _all_keys(item)
    return keys


# ---- flag ------------------------------------------------------------------


def test_flag_is_registered_and_defaults_off(tmp_path):
    assert config.ROLE_EVALUATION_RSI_EVIDENCE is False
    assert role_evaluation.rsi_evidence_enabled() is False
    conn = db.connect(str(tmp_path / "flag.db"))
    try:
        flags = {flag["key"]: flag for flag in features.list_flags(conn)}
        flag = flags["role_evaluation_rsi_evidence"]
        assert flag["config_attr"] == "ROLE_EVALUATION_RSI_EVIDENCE"
        assert flag["category"] == "evolution"
        assert flag["default"] is False
        assert flag["value"] is False
    finally:
        conn.close()


# ---- build_evidence --------------------------------------------------------


def test_build_evidence_omits_evaluations_when_flag_off(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_RSI_EVIDENCE", False)
    conn = db.connect(str(tmp_path / "off.db"))
    try:
        _seed_aggregate(conn)
        evidence = rsi_episodes.build_evidence(conn, "evo", limit=5)
        assert "evaluations" not in evidence
    finally:
        conn.close()


def test_build_evidence_adds_redacted_aggregate_when_flag_on(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_RSI_EVIDENCE", True)
    conn = db.connect(str(tmp_path / "on.db"))
    try:
        _seed_aggregate(conn)
        evidence = rsi_episodes.build_evidence(conn, "evo", limit=5)
        block = evidence["evaluations"]

        # Aggregate correctness mirrors role_evaluation.for_role.
        assert block["n"] == 4
        assert block["scored"] == 3
        assert block["insufficient"] == 1
        assert block["mean"] == pytest.approx(3.0)
        assert block["median"] == pytest.approx(3.0)
        assert block["distribution"] == {"1": 0, "2": 1, "3": 1, "4": 1, "5": 0}
        assert block["by_policy_kind"]["executor"]["n"] == 3
        assert block["by_policy_kind"]["executor"]["mean"] == pytest.approx(3.5)
        assert block["by_policy_kind"]["planner"]["n"] == 1
        assert block["by_policy_kind"]["planner"]["mean"] == pytest.approx(2.0)

        # Human calibration is summarised, never copied.
        override = block["human_override"]
        assert override["annotated"] == 2
        assert override["override_rate"] == pytest.approx(0.5)
        assert override["mean_delta"] == pytest.approx(-1.0)

        # REE-BOUNDARY-3: aggregate trends only — no per-task rows/scores and
        # no per-task comments, task ids, rater identity, or raw text.
        assert "recent" not in block
        text = json.dumps(evidence, ensure_ascii=False)
        assert "too slow" not in text
        assert "T-1" not in text
        forbidden = {"comment", "rater", "human_annotation", "supersedes_id",
                     "recent", "task_id"}
        leaked = _all_keys(block) & forbidden
        assert leaked == set(), leaked
    finally:
        conn.close()


# ---- rsi.status / rsi show -------------------------------------------------


def test_rsi_status_omits_evaluations_when_flag_off(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_RSI_EVIDENCE", False)
    conn = db.connect(str(tmp_path / "status-off.db"))
    try:
        _seed_aggregate(conn)
        status = rsi.status(conn, "evo")
        assert "evaluations" not in status
    finally:
        conn.close()


def test_rsi_status_adds_redacted_evaluations_when_flag_on(
        tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROLE_EVALUATION_RSI_EVIDENCE", True)
    conn = db.connect(str(tmp_path / "status-on.db"))
    try:
        _seed_aggregate(conn)
        status = rsi.status(conn, "evo")
        block = status["evaluations"]
        assert block["n"] == 4
        assert block["mean"] == pytest.approx(3.0)
        assert block["by_policy_kind"]["planner"]["mean"] == pytest.approx(2.0)
        assert block["human_override"]["override_rate"] == pytest.approx(0.5)
        assert "recent" not in block
        text = json.dumps(status, ensure_ascii=False)
        assert "too slow" not in text
        assert "T-1" not in text
        assert not ({"comment", "rater", "human_annotation", "recent", "task_id"}
                    & _all_keys(block))
    finally:
        conn.close()


async def test_rsi_show_api_surfaces_evaluations_when_flag_on(
        client, app, monkeypatch):
    """``anvil rsi show`` proxies GET status; the redacted block is served."""
    conn = db.open_conn(app.state.db_path)
    try:
        _seed_aggregate(conn)
    finally:
        conn.close()
    monkeypatch.setattr(config, "ROLE_EVALUATION_RSI_EVIDENCE", True)

    response = await client.get(
        f"{API}/rsi/roles/evo/status", headers=auth_headers("evo"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["evaluations"]["n"] == 4
    assert "too slow" not in response.text


# ---- boundary / allowlist --------------------------------------------------


def test_read_model_consumers_are_allowlisted():
    """REE-BOUNDARY-2: only UI read models and RSI evidence may read the family."""
    backend = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "backend" / "anvil")
    approved = role_evaluation.READ_MODEL_CONSUMERS
    reads = (
        "role_evaluation.for_task(",
        "role_evaluation.for_role(",
        "role_evaluation.rsi_evidence_block(",
    )
    offenders: set[str] = set()
    for path in backend.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if not any(token in text for token in reads):
            continue
        module = "anvil." + str(path.relative_to(backend)).replace(
            "/", ".")[:-3]
        if module == "anvil.services.role_evaluation":
            continue  # the service owns the read models
        if module not in approved:
            offenders.add(module)
    assert offenders == set(), sorted(offenders)
    # The allowlist must not silently grow to decision surfaces.
    assert "anvil.services.task_readiness" not in approved


def test_decision_surfaces_do_not_read_role_evaluations():
    """REE-BOUNDARY-1/2: these paths never consume the evaluation family."""
    for func in (rsi.soak_check, rsi.promote_candidate, roles.rollback,
                 task_readiness.evaluate_task_readiness):
        source = inspect.getsource(func)
        assert "role_evaluation" not in source, func.__qualname__

    # Table-string scan backs the function-level assertion.
    backend = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "backend" / "anvil")
    for rel in (
            "services/rsi.py",
            "services/role_performance.py",
            "services/role_space.py",
            "services/task_readiness.py",
            "services/roles.py",
    ):
        text = (backend / rel).read_text(encoding="utf-8")
        assert "role_evaluations" not in text, rel
