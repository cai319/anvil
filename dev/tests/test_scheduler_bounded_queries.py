"""v1.70 P1-2 / #153: bounded tick queries, N+1 removal and slow-phase cadence.

Acceptance covered here:

* timeline/mention lookups used by the tick are bounded (no full history load);
* interrupted-subagent reaping uses a JOIN / batch updates instead of N+1;
* governance preloads role -> runtime/definition once instead of per candidate;
* low-frequency governance/reconcile phases run on a cadence while
  monitor / created-run pump stay on every tick.
"""
from __future__ import annotations

import json

from anvil import config
from anvil.db import open_conn
from anvil.scheduler import Scheduler
from anvil.services import governance
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

from tests.graph.conftest import make_env

OLD = "2020-01-01T00:00:00+00:00"
NEW = "2020-01-02T00:00:00+00:00"


class _QueryRecorder:
    """Wrap a connection to record executed SQL without changing behaviour."""

    def __init__(self, conn):
        self._conn = conn
        self.queries: list[str] = []

    def execute(self, sql, *args, **kwargs):
        self.queries.append(str(sql))
        return self._conn.execute(sql, *args, **kwargs)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *exc):
        return self._conn.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _seed_task(conn, task_id="T-B", status="in_progress", assignee=None):
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, scope_paths_json, "
        "acceptance_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (task_id, "t", status, assignee, "[]", "[]", OLD, OLD))


def _seed_run(conn, run_id="R-B", task_id="T-B", status="suspended", role="dev"):
    conn.execute(
        "INSERT INTO runs (id, role_slug, task_id, status, started_at, timeout_seconds) "
        "VALUES (?,?,?,?,?,?)", (run_id, role, task_id, status, OLD, 3600))


def _insert_mention(conn, payload, *, role="dev", task_id="T-B", ts=OLD,
                    slice_key=None):
    """Insert a raw activity row the way legacy writers did (no resolved flags)."""
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, run_id, kind, payload_json, "
        "slice_key, created_at) VALUES (?,?,?,?,?,?,?)",
        (task_id, role, "R-B", "mention", json.dumps(payload), slice_key, ts))
    conn.commit()
    return cur.lastrowid


def _bulk_history(conn, task_id="T-B", count=400):
    for i in range(count):
        conn.execute(
            "INSERT INTO activities (task_id, role_slug, run_id, kind, "
            "payload_json, created_at) VALUES (?,?,?,?,?,?)",
            (task_id, "dev", "R-B", "comment", '{"body":"noise"}', OLD))


# ---------------------------------------------------------------------------
# Bounded timeline / mention lookups
# ---------------------------------------------------------------------------

def test_last_mention_is_scoped_and_picks_latest(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    tasks_service.mention(conn, "T-B", "dev", "tester", "first")
    # Newer mention in a different slice must not win when scoped.
    tasks_service.mention(conn, "T-B", "dev", "qa", "other slice", slice_key="cycle-2")
    tasks_service.mention(conn, "T-B", "dev", "tester", "second", slice_key="cycle-1")

    latest = tasks_service.last_mention(conn, "T-B", "dev", slice_key="cycle-1")
    assert latest is not None
    assert latest["payload"]["target"] == "tester"
    assert latest["payload"]["message"] == "second"
    assert latest["kind"] == "mention"
    assert latest["id"]

    # No mention for that role in scope -> None.
    assert tasks_service.last_mention(conn, "T-B", "tester") is None
    conn.close()


def test_waiting_for_human_does_not_load_full_timeline(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _seed_run(conn)
    _bulk_history(conn, count=500)
    tasks_service.mention(conn, "T-B", "dev", "human", "please confirm",
                          need_reply=True)
    conn.commit()

    def _boom(*args, **kwargs):
        raise AssertionError("waiting_for_human must not load the full timeline")

    monkeypatch.setattr(tasks_service, "timeline", _boom)

    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True
    # A blocking human request is not released by another role's mention:
    # only the human can answer it.
    tasks_service.mention(conn, "T-B", "tester", "dev", "answering for human")
    conn.commit()
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True
    # The human addressing the sender back settles the wait.
    tasks_service.mention(conn, "T-B", "human", "dev", "confirmed")
    conn.commit()
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is False
    conn.close()


def test_timeline_and_activities_resolve_legacy_human_mention(tmp_path, monkeypatch):
    """Old rows without persisted flags read as a resolved notification + parked."""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _insert_mention(conn, {"target": "human", "message": "进度：已完成第一步"})

    row = next(e for e in tasks_service.timeline(conn, "T-B") if e["kind"] == "mention")
    assert row["payload"]["reply_required"] is False
    assert row["payload"]["park_run"] is True
    assert row["payload"]["intent"] == "notify"

    activity = next(a for a in tasks_service.list_activities(conn, "T-B")
                    if a["kind"] == "mention")
    assert activity["payload"]["reply_required"] is False
    assert activity["payload"]["park_run"] is True
    assert activity["payload"]["intent"] == "notify"
    conn.close()


def test_timeline_uses_task_clarification_status_for_legacy_brief_confirm(
        tmp_path, monkeypatch):
    """The legacy brief-confirm heuristic keeps the task status as read context."""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    conn.execute("UPDATE tasks SET clarification_status='in_progress' WHERE id='T-B'")
    _insert_mention(conn, {"target": "human", "message": "请查看简报卡并确认或跳过"})

    row = next(e for e in tasks_service.timeline(conn, "T-B") if e["kind"] == "mention")
    assert row["payload"]["reply_required"] is True
    assert row["payload"]["park_run"] is True
    assert row["payload"]["intent"] == "ask"
    conn.close()


def test_last_mention_index_and_waiting_agree_on_legacy_parking(
        tmp_path, monkeypatch):
    """Legacy rows park; an explicit ``park_run=false`` row is not a wait."""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _insert_mention(conn, {"target": "human", "message": "progress"})

    last = tasks_service.last_mention(conn, "T-B", "dev")
    assert last is not None and last["payload"]["park_run"] is True
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True
    timeline = tasks_service.timeline(conn, "T-B")
    index = tasks_service.last_mention_index(timeline, "dev")
    assert index is not None
    assert timeline[index]["payload"]["message"] == "progress"

    # A newer notification that explicitly does not park must be skipped by
    # both bounded lookup and the timeline index scan.
    _insert_mention(
        conn, {"target": "human", "message": "FYI",
               "reply_required": False, "park_run": False},
        ts="2020-01-02T00:00:00+00:00")

    last = tasks_service.last_mention(conn, "T-B", "dev")
    assert last is not None and last["payload"]["message"] == "progress"
    timeline = tasks_service.timeline(conn, "T-B")
    index = tasks_service.last_mention_index(timeline, "dev")
    assert index is not None
    assert timeline[index]["payload"]["message"] == "progress"
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True
    conn.close()


def test_explicit_nonparking_mention_is_not_waiting(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _insert_mention(
        conn, {"target": "human", "message": "FYI",
               "reply_required": False, "park_run": False})

    assert tasks_service.last_mention(conn, "T-B", "dev") is None
    assert tasks_service.last_mention_index(
        tasks_service.timeline(conn, "T-B"), "dev") is None
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is False
    conn.close()


def _insert_activity(conn, *, role, kind, payload=None, ts=OLD,
                     cycle_key=None, step_id=None, workflow_id=None,
                     task_id="T-B"):
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, "
        "created_at, slice_key, cycle_key, step_id, workflow_id) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (task_id, role, kind, json.dumps(payload or {}), ts,
         cycle_key, cycle_key, step_id, workflow_id))
    conn.commit()
    return cur.lastrowid


def test_waiting_for_human_ignores_out_of_scope_human_activity(
        tmp_path, monkeypatch):
    """Scheduler scope parity: only in-scope human activity clears the wait."""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _insert_mention(conn, {"target": "human", "message": "confirm"}, ts=OLD)

    # Cycle-level wait (both args None) ignores a human action inside a cycle.
    _insert_activity(conn, role="human", kind="comment", ts=NEW, cycle_key="C2")
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True

    # In-scope (cycle_key IS NULL) human action clears it.
    _insert_activity(conn, role="human", kind="comment",
                     ts="2020-01-03T00:00:00+00:00")
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is False
    conn.close()


def test_waiting_for_human_uses_slice_scope(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _insert_mention(conn, {"target": "human", "message": "confirm"},
                    slice_key="C1", ts=OLD)

    _insert_activity(conn, role="human", kind="comment", ts=NEW,
                     cycle_key="C2")
    assert tasks_service.waiting_for_human(
        conn, "T-B", "dev", slice_key="C1") is True

    _insert_activity(conn, role="human", kind="comment",
                     ts="2020-01-03T00:00:00+00:00", cycle_key="C1")
    assert tasks_service.waiting_for_human(
        conn, "T-B", "dev", slice_key="C1") is False
    conn.close()


def test_waiting_for_human_stops_on_mention_back(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _insert_mention(conn, {"target": "human", "message": "confirm"}, ts=OLD)
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True

    # Another role mentions the waiting role back: new work, not a human wait.
    _insert_mention(conn, {"target": "dev", "message": "please do this"},
                    role="tester", ts=NEW)
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is False
    conn.close()


def test_waiting_for_human_ignores_step_recovered_event(tmp_path, monkeypatch):
    """Event clears suppress the inbox row but never release a parked run."""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, "
        "created_at, updated_at) VALUES ('W-B','T-B','{}','running',?,?)",
        (OLD, OLD))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, "
        "status, updated_at) VALUES ('W-B','S1','x','dev','running',?)",
        (OLD,))
    conn.commit()
    _insert_mention(
        conn, {"target": "human", "message": "step failed",
               "event": "step_failed", "workflow_id": "W-B", "step_id": "S1"},
        ts=OLD)

    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True
    conn.close()


def test_waiting_for_human_ignores_brief_confirmed_and_role_bound_events(
        tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    conn.execute(
        "UPDATE tasks SET clarification_confirmed_at=? WHERE id='T-B'",
        ("2020-01-02T00:00:00+00:00",))
    _insert_mention(conn, {"target": "human", "message": "确认简报"}, ts=OLD)
    assert tasks_service.waiting_for_human(conn, "T-B", "dev") is True

    conn2 = open_conn(env["db_path"])
    conn2.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES ('T-RB','t','in_progress','[]','[]',?,?)",
        (OLD, OLD))
    _insert_mention(
        conn2, {"target": "human", "message": "role",
                "event": "role_suggestion_rejected"}, task_id="T-RB", ts=OLD)
    conn2.execute(
        "INSERT INTO task_assignees (task_id, role_slug, joined_at) "
        "VALUES ('T-RB','dev',?)", (NEW,))
    conn2.commit()
    assert tasks_service.waiting_for_human(conn2, "T-RB", "dev") is True
    conn.close()
    conn2.close()


def test_waiting_for_busy_role_is_bounded(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _bulk_history(conn, count=500)
    tasks_service.mention(conn, "T-B", "dev", "tester", "please review")
    conn.commit()

    def _boom(*args, **kwargs):
        raise AssertionError("busy-role wait check must not load the full timeline")

    monkeypatch.setattr(tasks_service, "timeline", _boom)

    sched = Scheduler(env["db_path"], env["orch"])
    # Peer idle -> not waiting.
    assert sched._waiting_for_busy_role(conn, "T-B", "dev") is False
    # Peer actively running -> legitimately waiting.
    _seed_run(conn, run_id="R-T", task_id="T-B", status="running", role="tester")
    conn.commit()
    assert sched._waiting_for_busy_role(conn, "T-B", "dev") is True
    # Peer replied back -> no longer waiting.
    tasks_service.mention(conn, "T-B", "tester", "dev", "done")
    conn.commit()
    assert sched._waiting_for_busy_role(conn, "T-B", "dev") is False
    conn.close()


# ---------------------------------------------------------------------------
# Interrupted subagent reaping: JOIN + batch updates (no N+1)
# ---------------------------------------------------------------------------

def test_reap_interrupted_subagents_uses_join_not_per_row_lookup(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    _seed_run(conn, run_id="R-DONE", status="completed")
    _seed_run(conn, run_id="R-FAIL", status="failed")
    _seed_run(conn, run_id="R-LIVE", status="running")
    stamp = now_iso()
    rows = [
        ("sa-deleted", "R-MISSING", "dev", "tool-a"),
        ("sa-done", "R-DONE", "dev", "tool-b"),
        ("sa-fail", "R-FAIL", "dev", "tool-c"),
        ("sa-live", "R-LIVE", "dev", "tool-d"),
    ]
    for sid, run_id, role, tool in rows:
        conn.execute(
            "INSERT INTO run_subagents (id, run_id, role_slug, tool_use_id, "
            "status, started_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (sid, run_id, role, tool, "running", stamp, stamp))
    conn.commit()

    recorder = _QueryRecorder(conn)
    Scheduler(env["db_path"], env["orch"])._reap_interrupted_subagents(recorder)

    per_row = [q for q in recorder.queries
               if "FROM runs WHERE id=?" in q or "FROM runs WHERE id = ?" in q]
    assert per_row == [], f"per-row run lookup still present: {per_row}"

    statuses = {
        r["id"]: (r["status"], r["interrupt_reason"])
        for r in conn.execute("SELECT id, status, interrupt_reason FROM run_subagents")
    }
    assert statuses["sa-deleted"] == ("interrupted", "run_deleted")
    assert statuses["sa-done"] == ("interrupted", "run_completed")
    assert statuses["sa-fail"] == ("interrupted", "run_failed")
    assert statuses["sa-live"] == ("running", None)
    conn.close()


def test_nudge_skips_external_work_probe_for_running_step(tmp_path, monkeypatch):
    """Running steps continue unconditionally; do not reload their workflow just to
    compute a result the loop throws away."""
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn)
    conn.execute(
        "INSERT INTO workflows (id, task_id, definition_json, status, created_at, "
        "updated_at) VALUES ('W-B', 'T-B', '{}', 'running', ?, ?)", (OLD, OLD))
    conn.execute(
        "INSERT INTO workflow_steps (workflow_id, step_id, title, role_slug, status, "
        "run_id, started_at, updated_at) VALUES ('W-B','S1','x','dev','running',"
        "'R-B',?,?)", (OLD, OLD))
    _seed_run(conn, run_id="R-B", status="running")
    conn.commit()

    recorder = _QueryRecorder(conn)
    Scheduler(env["db_path"], env["orch"])._nudge_stalled(recorder)
    wf_loads = [q for q in recorder.queries if "FROM workflows WHERE id=?" in q]
    assert wf_loads == [], f"workflow reloaded for a running step: {wf_loads}"
    conn.close()


# ---------------------------------------------------------------------------
# Governance role -> runtime preload (no per-candidate role query)
# ---------------------------------------------------------------------------

def test_governance_tick_preloads_role_definitions_once(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    conn = open_conn(env["db_path"])
    _seed_task(conn, task_id="T-A", status="todo", assignee="dev")
    _seed_task(conn, task_id="T-C", status="todo", assignee="dev")
    conn.commit()

    recorder = _QueryRecorder(conn)
    governance.tick(recorder, dispatch=True)
    conn.commit()

    # runtime/max_parallel lookups must come from the preloaded map, not per candidate.
    per_role = [q for q in recorder.queries
                if "definition_json FROM roles WHERE slug=?" in q]
    assert per_role == [], f"per-candidate role query still present: {per_role}"
    conn.close()


# ---------------------------------------------------------------------------
# Slow-phase cadence; monitor / pump stay every tick
# ---------------------------------------------------------------------------

def test_slow_phases_cadence_keeps_monitor_and_pump_every_tick(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_SLOW_PHASE_INTERVAL", 15.0)
    sched = Scheduler(env["db_path"], env["orch"])

    calls = {"slow": 0, "monitor": 0, "pump": 0}

    def _slow(_conn):
        calls["slow"] += 1

    def _monitor(_conn):
        calls["monitor"] += 1

    def _pump(_conn):
        calls["pump"] += 1

    sched._phase_domains = lambda conn: (
        ("maintenance", (("reconcile_knowledge_completion", lambda: _slow(conn)),)),
        ("monitor", (("monitor", lambda: _monitor(conn)),)),
        ("recovery", (("pump_created", lambda: _pump(conn)),)),
    )

    clock = {"t": 0.0}
    sched._monotonic = lambda: clock["t"]

    sched.tick_once()
    assert calls == {"slow": 1, "monitor": 1, "pump": 1}

    # 5s later: slow phase skipped, hot phases still run.
    clock["t"] = 5.0
    sched.tick_once()
    assert calls == {"slow": 1, "monitor": 2, "pump": 2}

    # 16s after the first run: cadence elapsed, slow phase runs again.
    clock["t"] = 16.0
    sched.tick_once()
    assert calls == {"slow": 2, "monitor": 3, "pump": 3}

    # A dirty marker forces the slow phase even inside the window.
    clock["t"] = 20.0
    sched.mark_phase_dirty("maintenance.reconcile_knowledge_completion")
    sched.tick_once()
    assert calls == {"slow": 3, "monitor": 4, "pump": 4}
