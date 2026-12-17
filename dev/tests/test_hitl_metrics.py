"""H11: HITL metrics, SLA and noise report.

Tests drive the two public seams from the spec: ``hitl_metrics.snapshot`` /
``hitl_metrics.noise_report`` are pure read models over seeded ``human_todos``
and audit rows, and SLA defaults are observable through the ``human_todos``
lifecycle (a todo's ``due_at``). Nothing here asserts private helpers or SQL.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from anvil import config
from anvil.db import connect
from anvil.services import hitl_metrics
from anvil.services import human_todo_sources
from anvil.services import human_todos as ht

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _upsert(conn, *, now: datetime = NOW, **overrides) -> ht.HumanTodo:
    data = {
        "object_type": "task",
        "object_id": "T1",
        "action": "review",
        "kind": "l1_gate",
        "title": "Review task",
        "context": {},
        "provenance": "tests",
        "now": _iso(now),
    }
    data.update(overrides)
    if "source" not in overrides:
        shape = (data["kind"], data["object_type"], data["action"])
        data["source"] = next(
            (definition.id for definition in human_todo_sources.sources()
             if any(item.key == shape for item in definition.shapes)),
            "task_review")
    return ht.upsert(conn, **data)


def _hours_between(start: str, end: str) -> float:
    a = datetime.fromisoformat(start)
    b = datetime.fromisoformat(end)
    return (b - a).total_seconds() / 3600.0


@pytest.fixture
def conn():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# SLA due dates: defaults, severity/irreversible rules, overrides, stability
# ---------------------------------------------------------------------------


def test_l2_request_gets_24h_sla(conn):
    todo = _upsert(
        conn, kind="l2_request", object_type="mention",
        object_id="A1", action="reply")
    assert todo.due_at is not None
    assert _hours_between(todo.created_at, todo.due_at) == pytest.approx(24.0)


def test_other_l1_gate_gets_24h_sla(conn):
    todo = _upsert(conn)  # task review, l1_gate
    assert _hours_between(todo.created_at, todo.due_at) == pytest.approx(24.0)


def test_critical_finding_gets_8h_sla(conn):
    todo = _upsert(
        conn, object_type="finding", object_id="F1", action="confirm",
        context={"severity": "critical"})
    assert _hours_between(todo.created_at, todo.due_at) == pytest.approx(8.0)


def test_irreversible_gate_gets_8h_sla(conn):
    todo = _upsert(
        conn, object_type="workflow_step", object_id="W1:S1",
        action="review", context={"irreversible": True})
    assert _hours_between(todo.created_at, todo.due_at) == pytest.approx(8.0)


def test_l4_notice_and_l3_ops_have_no_sla(conn):
    notice = _upsert(
        conn, kind="l4_notice", object_type="mention", object_id="A2",
        action="acknowledge_notice")
    ops = _upsert(
        conn, kind="l3_ops", object_type="run", object_id="R1", action="repair")
    assert notice.due_at is None
    assert ops.due_at is None


def test_sla_env_map_overrides_kind_and_condition(conn, monkeypatch):
    monkeypatch.setattr(config, "HITL_SLA_HOURS",
                        {"l2_request": 2, "critical": 1}, raising=False)
    reply = _upsert(
        conn, kind="l2_request", object_type="mention",
        object_id="A3", action="reply")
    critical = _upsert(
        conn, object_type="finding", object_id="F2", action="confirm",
        context={"severity": "critical"})
    assert _hours_between(reply.created_at, reply.due_at) == pytest.approx(2.0)
    assert _hours_between(critical.created_at, critical.due_at) == pytest.approx(1.0)


def test_sla_override_can_disable_a_kind(conn, monkeypatch):
    monkeypatch.setattr(config, "HITL_SLA_HOURS", {"l1_gate": None},
                        raising=False)
    todo = _upsert(conn)
    assert todo.due_at is None


def test_existing_due_at_is_not_slid_on_refresh(conn):
    first = _upsert(conn)
    original_due = first.due_at
    second = _upsert(conn, now=NOW + timedelta(hours=3))
    assert second.due_at == original_due


def test_explicit_due_at_wins(conn):
    explicit = _iso(NOW + timedelta(days=5))
    todo = _upsert(conn, due_at=explicit)
    assert todo.due_at == explicit


# ---------------------------------------------------------------------------
# snapshot: open by kind/age, duplicate, transfer, latency, autonomy, orphan,
# noise and SLA rates. Expected values are worked out by hand from the seeds.
# ---------------------------------------------------------------------------


def _task_row(conn, task_id: str, *, status: str = "todo") -> None:
    stamp = _iso(NOW - timedelta(hours=100))
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES (?,?,?,?,?)", (task_id, task_id, status, stamp, stamp))


def _activity_row(conn, activity_id: int, task_id: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO activities "
        "(id, task_id, role_slug, kind, payload_json, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (activity_id, task_id, "pm", "mention", "{}",
         _iso(NOW - timedelta(hours=100))))


def _seed_metrics(conn) -> None:
    _task_row(conn, "T1")
    _task_row(conn, "T2")
    _activity_row(conn, 101, "T1")
    _activity_row(conn, 102, "T1")
    _upsert(conn, object_id="T1", task_id="T1", now=NOW - timedelta(hours=30),
            title="L1 review")
    _upsert(conn, object_type="finding", object_id="F1", action="confirm",
            context={"severity": "critical"}, task_id="T1",
            now=NOW - timedelta(hours=5))
    _upsert(conn, kind="l2_request", object_type="mention", object_id="101",
            action="reply", task_id="T1", now=NOW - timedelta(hours=2))
    _upsert(conn, kind="l3_ops", object_type="run", object_id="R1",
            action="repair", now=NOW - timedelta(hours=10))
    _upsert(conn, kind="l4_notice", object_type="mention", object_id="102",
            action="acknowledge_notice", task_id="T1",
            now=NOW - timedelta(hours=1))
    # Resolved rows: 24h and 10h latency; one system-resolved, one human.
    a = _upsert(conn, object_id="T2", task_id="T2", now=NOW - timedelta(hours=48))
    ht.resolve(conn, a.id, by="system", now=_iso(NOW - timedelta(hours=24)))
    b = _upsert(conn, kind="l2_request", object_type="mention", object_id="103",
                action="reply", now=NOW - timedelta(hours=20))
    ht.resolve(conn, b.id, by="human", now=_iso(NOW - timedelta(hours=10)))


def test_snapshot_open_by_kind_age_and_blocking(conn):
    _seed_metrics(conn)
    snap = hitl_metrics.snapshot(conn, now=_iso(NOW))
    opened = snap["open"]
    assert opened["total"] == 5
    assert opened["by_kind"] == {
        "l1_gate": 2, "l2_request": 1, "l3_ops": 1, "l4_notice": 1}
    assert opened["blocking"] == 3  # two L1 + one L2
    assert opened["by_age_bucket"] == {
        "<8h": 3, "8-24h": 1, "24-72h": 1, ">=72h": 0}
    assert opened["avg_age_hours"] == pytest.approx(
        (30 + 5 + 2 + 10 + 1) / 5, abs=0.1)
    assert opened["max_age_hours"] == pytest.approx(30.0, abs=0.1)


def test_snapshot_duplicate_rate_counts_extra_open_todos_per_object(conn):
    _task_row(conn, "T1")
    _upsert(conn, object_type="finding", object_id="F1", action="confirm")
    _upsert(conn, object_type="finding", object_id="F1",
            action="mark_false_positive")
    _upsert(conn, object_id="T1", task_id="T1")
    snap = hitl_metrics.snapshot(conn, now=_iso(NOW))
    dup = snap["duplicate"]
    assert dup["objects_with_multiple"] == 1
    assert dup["extra_open"] == 1
    assert dup["rate"] == pytest.approx(1 / 3, abs=0.001)


def test_snapshot_transfer_and_autonomy_rates(conn):
    _seed_metrics(conn)
    snap = hitl_metrics.snapshot(conn, now=_iso(NOW))
    transfer = snap["transfer"]
    # L3 ops share of L1+L2+L3 todos (both open and resolved).
    assert transfer["l3_ops"] == 1
    assert transfer["human_actions"] == 6
    assert transfer["rate"] == pytest.approx(1 / 6, abs=0.001)
    autonomy = snap["autonomy"]
    assert autonomy["resolved"] == 2
    assert autonomy["autonomous"] == 1
    assert autonomy["human"] == 1
    assert autonomy["rate"] == pytest.approx(0.5)


def test_snapshot_decision_latency_by_kind(conn):
    _seed_metrics(conn)
    snap = hitl_metrics.snapshot(conn, now=_iso(NOW))
    latency = snap["decision_latency"]
    assert latency["by_kind"]["l1_gate"]["count"] == 1
    assert latency["by_kind"]["l1_gate"]["avg_seconds"] == pytest.approx(
        24 * 3600)
    assert latency["by_kind"]["l2_request"]["avg_seconds"] == pytest.approx(
        10 * 3600)
    assert latency["overall"]["count"] == 2
    assert latency["overall"]["avg_seconds"] == pytest.approx(17 * 3600)


def test_snapshot_orphan_rate_open_todos_on_terminal_objects(conn):
    _task_row(conn, "T-OK")
    _upsert(conn, object_id="T-OK", task_id="T-OK")
    _upsert(conn, object_id="T-GONE", task_id="T-GONE")
    snap = hitl_metrics.snapshot(conn, now=_iso(NOW))
    orphan = snap["orphan"]
    assert orphan["open"] == 1
    assert orphan["total_open"] == 2
    assert orphan["rate"] == pytest.approx(0.5)


def test_snapshot_noise_stays_out_of_main_list_by_design(conn):
    _activity_row(conn, 201, "T1")
    _upsert(conn, kind="l4_notice", object_type="mention", object_id="201",
            action="acknowledge_notice")
    _upsert(conn, object_id="T1", task_id="T1")
    # The separate board bucket is not part of the main decision list either.
    _upsert(conn, object_type="finding_board", object_id="T1",
            action="confirm_board")
    snap = hitl_metrics.snapshot(conn, now=_iso(NOW))
    noise = snap["noise"]
    assert noise["l4_open_notices"] == 1
    assert noise["l4_in_main"] == 0
    assert noise["main_total"] == 1
    assert noise["rate"] == 0.0


def test_snapshot_sla_overdue_rate(conn):
    _seed_metrics(conn)
    snap = hitl_metrics.snapshot(conn, now=_iso(NOW))
    sla = snap["sla"]
    assert sla["due"] == 3          # two L1 + one L2 have due dates
    assert sla["overdue"] == 1      # the 30h-old L1 review
    assert sla["overdue_by_kind"] == {"l1_gate": 1}
    assert sla["rate"] == pytest.approx(1 / 3, abs=0.001)


def test_snapshot_scopes_by_task_and_window(conn):
    _task_row(conn, "T1")
    _task_row(conn, "T2")
    _upsert(conn, object_id="T1", task_id="T1", now=NOW - timedelta(hours=2))
    _upsert(conn, object_id="T2", task_id="T2", now=NOW - timedelta(hours=30))
    scoped = hitl_metrics.snapshot(conn, now=_iso(NOW), task_id="T1")
    assert scoped["open"]["total"] == 1
    windowed = hitl_metrics.snapshot(
        conn, now=_iso(NOW), since=_iso(NOW - timedelta(hours=10)))
    assert windowed["open"]["total"] == 1


# ---------------------------------------------------------------------------
# noise_report: L4 producers grouped by producer and root cause
# ---------------------------------------------------------------------------


def _notice(conn, object_id: str, *, provenance: str, project: str,
            now: datetime = NOW) -> ht.HumanTodo:
    return _upsert(
        conn, kind="l4_notice", object_type="mention", object_id=object_id,
        action="acknowledge_notice", provenance=provenance,
        context={"source": "mention_notice", "project": project}, now=now)


def test_noise_report_groups_by_producer_and_root_cause(conn):
    _activity_row(conn, 301, "T1")
    _activity_row(conn, 302, "T1")
    _activity_row(conn, 303, "T1")
    a = _notice(conn, "301", provenance="human_todo_sync:notice", project="p1")
    _notice(conn, "302", provenance="human_todo_sync:notice", project="p1")
    _notice(conn, "303", provenance="human_todo_sync:notice", project="p1")
    ht.resolve(conn, a.id, by="human", now=_iso(NOW - timedelta(minutes=5)))
    _upsert(conn, kind="l4_notice", object_type="task", object_id="T1",
            action="acknowledge_notice", task_id="T1",
            provenance="reconciler", context={}, now=NOW)
    # Non-noise todos never appear in the noise report.
    _upsert(conn, object_id="T1", task_id="T1")

    report = hitl_metrics.noise_report(conn, now=_iso(NOW))
    assert report["total"] == 4
    assert report["open"] == 3
    assert report["resolved"] == 1

    by_producer = {row["producer"]: row for row in report["by_producer"]}
    assert by_producer["human_todo_sync:notice"]["count"] == 3
    assert by_producer["human_todo_sync:notice"]["open"] == 2
    assert by_producer["human_todo_sync:notice"]["resolved"] == 1
    assert by_producer["human_todo_sync:notice"]["root_causes"][
        "mention:acknowledge_notice"] == 3
    assert by_producer["reconciler"]["count"] == 1

    by_cause = {row["root_cause"]: row for row in report["by_root_cause"]}
    assert by_cause["mention:acknowledge_notice"]["count"] == 3
    assert by_cause["task:acknowledge_notice"]["count"] == 1


# ---------------------------------------------------------------------------
# mark_overdue: computed overdue + one idempotent reminder audit per todo/day
# ---------------------------------------------------------------------------


def _overdue_audits(conn) -> list[dict]:
    return [
        {"action": row["action"], "payload": row["payload_json"]}
        for row in conn.execute(
            "SELECT action, payload_json FROM audit "
            "WHERE action='hitl.sla_overdue' ORDER BY id")
    ]


def test_mark_overdue_emits_one_reminder_per_todo_per_day(conn):
    _task_row(conn, "T1")
    _upsert(conn, object_id="T1", task_id="T1",
            now=NOW - timedelta(hours=30))  # due 24h after creation -> overdue
    _upsert(conn, kind="l2_request", object_type="mention", object_id="401",
            action="reply", task_id="T1", now=NOW - timedelta(hours=30))
    _upsert(conn, object_id="T2", task_id="T1",
            now=NOW - timedelta(hours=1))  # not overdue
    before = conn.execute("SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"]

    first = hitl_metrics.mark_overdue(conn, now=_iso(NOW))
    assert first["overdue"] == 2
    assert first["reminders"] == 2
    assert len(_overdue_audits(conn)) == 2

    # Same day: idempotent.
    second = hitl_metrics.mark_overdue(
        conn, now=_iso(NOW + timedelta(hours=2)))
    assert second["reminders"] == 0
    assert len(_overdue_audits(conn)) == 2

    # Next day: exactly one new reminder per overdue todo. The third todo
    # (created one hour before NOW with a 24h SLA) is overdue by then too.
    third = hitl_metrics.mark_overdue(
        conn, now=_iso(NOW + timedelta(days=1)))
    assert third["overdue"] == 3
    assert third["reminders"] == 3
    assert len(_overdue_audits(conn)) == 5

    # Original todo state is untouched; the only added row is the L4 SLA notice.
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos WHERE state='open'").fetchone()["n"] == 4
    assert conn.execute("SELECT COUNT(*) AS n FROM human_todos").fetchone()["n"] == before + 1


def test_mark_overdue_creates_one_l4_notice_per_task_per_day(conn, monkeypatch):
    _task_row(conn, "T1")
    _upsert(conn, object_id="T1", task_id="T1",
            now=NOW - timedelta(hours=30))
    _upsert(conn, kind="l2_request", object_type="mention", object_id="401",
            action="reply", task_id="T1", now=NOW - timedelta(hours=30))

    first = hitl_metrics.mark_overdue(conn, now=_iso(NOW))
    assert first["notices"] == 1
    notice = ht.get(conn, ("task", "T1", "acknowledge_notice"))
    assert notice is not None
    assert notice.kind.value == "l4_notice"
    assert notice.blocking is False
    assert notice.context["date"] == NOW.date().isoformat()
    assert len(notice.context["todo_ids"]) == 2
    assert notice.provenance == "hitl_metrics:sla"

    # Same day: one notice, no duplicate.
    second = hitl_metrics.mark_overdue(conn, now=_iso(NOW + timedelta(hours=2)))
    assert second["notices"] == 1
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos WHERE kind='l4_notice'"
    ).fetchone()["n"] == 1

    # Acknowledged notice is reopened the next day with the new date.
    ht.ack(conn, notice.id, by="human", now=_iso(NOW + timedelta(hours=3)))
    third = hitl_metrics.mark_overdue(
        conn, now=_iso(NOW + timedelta(days=1)))
    reopened = ht.get(conn, notice.id)
    assert third["notices"] == 1
    assert reopened.state is ht.HumanTodoState.OPEN
    assert reopened.context["date"] == (NOW + timedelta(days=1)).date().isoformat()

    # No L1/L2 todo was fabricated and the original due dates are untouched.
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM human_todos WHERE kind IN ('l1_gate','l2_request')"
    ).fetchone()["n"] == 2
