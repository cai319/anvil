"""Mention delivery core (ticket 01): outbox rows, state machine, backfill."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from anvil.db import connect
from anvil.services import agent_inbox, mentions
from anvil.services import tasks as tasks_service
from anvil.util import now_iso

OLD = "2026-01-01T00:00:00+00:00"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "mention-delivery.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at) "
        "VALUES ('T1','t','in_progress',?,?)", (now, now))
    for slug in ("pm", "qa", "dev"):
        c.execute(
            "INSERT INTO roles (slug, display_name, home_path, created_at, "
            "updated_at, enabled) VALUES (?,?,?,?,?,1)",
            (slug, slug.upper(), f"agents/{slug}", now, now))
    c.commit()
    try:
        yield c
    finally:
        c.close()


def _deliveries(conn, activity_id=None):
    sql = "SELECT * FROM mention_deliveries"
    params: tuple = ()
    if activity_id is not None:
        sql += " WHERE activity_id=?"
        params = (activity_id,)
    sql += " ORDER BY role_slug"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _last_activity(conn):
    row = conn.execute(
        "SELECT * FROM activities WHERE task_id='T1' AND kind='mention' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


# --- migration --------------------------------------------------------------


def test_migration_creates_delivery_table_and_indexes(conn):
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='mention_deliveries'").fetchone()
    assert table is not None
    indexes = {
        r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND tbl_name='mention_deliveries'").fetchall()
    }
    assert {
        "uq_mention_deliveries_recipient",
        "idx_mention_deliveries_role_state",
        "idx_mention_deliveries_task",
    } <= indexes


def test_migration_is_idempotent_and_does_not_bump_schema_version(conn):
    from anvil.db.constants import SCHEMA_VERSION, _setting
    from anvil.db.migrations import _migrate_mention_deliveries_v1

    assert _setting(conn, "schema.mention_deliveries_v1") == "1"
    before = conn.execute(
        "SELECT COUNT(*) AS n FROM mention_deliveries").fetchone()["n"]
    conn.execute("DELETE FROM settings WHERE key='schema.mention_deliveries_v1'")
    _migrate_mention_deliveries_v1(conn)
    _migrate_mention_deliveries_v1(conn)
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM mention_deliveries").fetchone()["n"] == before
    assert SCHEMA_VERSION == 5


# --- send -------------------------------------------------------------------


def test_send_writes_one_activity_and_one_delivery_per_recipient(conn):
    result = mentions.send(
        conn, task_id="T1", sender="pm", body="@qa @dev: 请会签",
        mentions=["qa", "dev"])

    activities = conn.execute(
        "SELECT COUNT(*) AS n FROM activities WHERE task_id='T1' "
        "AND kind='mention'").fetchone()["n"]
    assert activities == 1
    deliveries = _deliveries(conn, result["activity_id"])
    assert {d["role_slug"]: d["state"] for d in deliveries} == {
        "qa": "pending", "dev": "pending"}

    payload = json.loads(_last_activity(conn)["payload_json"])
    assert payload["recipients"] == ["qa", "dev"]
    assert payload["target"] == "qa"
    assert payload["message"] == "请会签"           # leading @ list stripped
    assert payload["reply_required"] is False


def test_timeline_exposes_per_recipient_delivery_states(conn):
    """Chat card read model: one additive map, no frontend inference."""
    result = mentions.send(
        conn, task_id="T1", sender="pm", body="请会签",
        mentions=["qa", "dev"])
    qa_delivery = next(d for d in _deliveries(conn, result["activity_id"])
                       if d["role_slug"] == "qa")
    mentions.mark(conn, qa_delivery["id"], mentions.UNDELIVERABLE)

    entry = next(e for e in tasks_service.timeline(conn, "T1")
                 if e["kind"] == "mention")
    assert entry["payload"]["recipients"] == ["qa", "dev"]
    assert entry["payload"]["delivery_states"] == {
        "qa": "undeliverable", "dev": "pending"}


def test_send_dedupes_recipients_and_rejects_empty(conn):
    mentions.send(conn, task_id="T1", sender="pm", body="hi",
                  mentions=["qa", "qa", "dev"])
    assert [d["role_slug"] for d in _deliveries(conn)] == ["dev", "qa"]

    with pytest.raises(ValueError):
        mentions.send(conn, task_id="T1", sender="pm", body="hi", mentions=[])


def test_send_human_and_role_mix_keeps_human_intent(conn):
    result = mentions.send(
        conn, task_id="T1", sender="dev", body="请确认方案",
        mentions=["dev", "human"],
        intent_flags={"need_reply": True})

    payload = json.loads(_last_activity(conn)["payload_json"])
    assert payload["target"] == "human"
    assert payload["recipients"] == ["dev", "human"]
    assert payload["reply_required"] is True
    states = {d["role_slug"]: d["state"]
              for d in _deliveries(conn, result["activity_id"])}
    assert states == {"dev": "pending", "human": "pending"}


def test_human_delivery_state_drives_lifecycle(conn):
    from anvil.services.mention_lifecycle import (
        DELIVERY_READ, DELIVERY_SUPPRESSED, MentionState,
        resolve_mention_lifecycle,
    )

    result = mentions.send(
        conn, task_id="T1", sender="pm", body="请确认方案",
        mentions=["human"], intent_flags={"need_reply": True})
    activity_id = result["activity_id"]

    live = resolve_mention_lifecycle(conn, activity_id, task_scoped=True)
    assert live.state is MentionState.LIVE
    assert live.responded is False

    assert mentions.mark_human(
        conn, activity_id, mentions.READ, by="human") is True
    answered = resolve_mention_lifecycle(conn, activity_id, task_scoped=True)
    assert answered.state is MentionState.ANSWERED
    assert answered.responded is True
    assert answered.reason == DELIVERY_READ
    # read -> answered is legal; answered is settled and never resurrected.
    assert mentions.mark_human(
        conn, activity_id, mentions.ANSWERED, by="human") is True
    assert mentions.mark_human(
        conn, activity_id, mentions.PENDING, by="human") is False

    withdrawn = mentions.send(
        conn, task_id="T1", sender="pm", body="请确认另一件事",
        mentions=["human"], intent_flags={"need_reply": True})
    mentions.suppress_for_activity(conn, withdrawn["activity_id"])
    suppressed = resolve_mention_lifecycle(
        conn, withdrawn["activity_id"], task_scoped=True)
    assert suppressed.state is MentionState.SUPPRESSED
    assert suppressed.reason == DELIVERY_SUPPRESSED


def test_answer_human_deliveries_only_matches_sender_and_recipient(conn):
    mixed = mentions.send(
        conn, task_id="T1", sender="pm", body="请确认",
        mentions=["human", "qa"], intent_flags={"need_reply": True})
    other = mentions.send(
        conn, task_id="T1", sender="dev", body="也请确认",
        mentions=["human"], intent_flags={"need_reply": True})

    changed = mentions.answer_human_deliveries(
        conn, task_id="T1", sender_role="pm", by="human")
    assert changed == 1

    states = {(d["activity_id"], d["role_slug"]): d["state"]
              for d in _deliveries(conn)}
    assert states[(mixed["activity_id"], "human")] == "answered"
    assert states[(mixed["activity_id"], "qa")] == "pending"
    assert states[(other["activity_id"], "human")] == "pending"


def test_legacy_single_target_write_also_records_a_delivery(conn):
    tasks_service.mention(conn, "T1", "pm", "qa", "直接写时间线")
    activity = _last_activity(conn)
    deliveries = _deliveries(conn, activity["id"])
    assert len(deliveries) == 1
    assert deliveries[0]["role_slug"] == "qa"
    # Legacy internal mentions keep inbox visibility but are not outbox jobs.
    assert deliveries[0]["state"] == "woken"


# --- state machine ----------------------------------------------------------


def test_mark_transitions_and_rejects_illegal_moves(conn):
    result = mentions.send(conn, task_id="T1", sender="pm", body="hi",
                           mentions=["qa"])
    delivery_id = _deliveries(conn, result["activity_id"])[0]["id"]

    assert mentions.mark(conn, delivery_id, "notified")["state"] == "notified"
    assert mentions.mark(conn, delivery_id, "woken")["state"] == "woken"
    read = mentions.mark(conn, delivery_id, "read", by="qa")
    assert read["state"] == "read"
    assert read["resolved_by"] == "qa"
    assert mentions.mark(conn, delivery_id, "answered", by="qa")["state"] == "answered"
    with pytest.raises(ValueError):
        mentions.mark(conn, delivery_id, "pending")


def test_suppress_for_activity_only_touches_unresponded(conn):
    result = mentions.send(conn, task_id="T1", sender="pm", body="hi",
                           mentions=["qa", "dev"])
    rows = {d["role_slug"]: d for d in _deliveries(conn, result["activity_id"])}
    mentions.mark(conn, rows["qa"]["id"], "answered", by="qa")

    mentions.suppress_for_activity(conn, result["activity_id"], note="withdrawn")
    after = {d["role_slug"]: d["state"]
             for d in _deliveries(conn, result["activity_id"])}
    assert after == {"qa": "answered", "dev": "suppressed"}


def test_pending_reads_only_unread_deliveries_for_role(conn):
    result = mentions.send(conn, task_id="T1", sender="pm", body="请处理",
                           mentions=["qa", "dev"])
    qa_pending = mentions.pending(conn, "qa")
    assert [p["activity_id"] for p in qa_pending] == [result["activity_id"]]
    assert qa_pending[0]["message"] == "请处理"
    assert qa_pending[0]["sender"] == "pm"

    delivery_id = qa_pending[0]["delivery_id"]
    mentions.mark(conn, delivery_id, "read", by="qa")
    assert mentions.pending(conn, "qa") == []
    assert [p["role_slug"] for p in mentions.pending(conn, "dev")] == ["dev"]


# --- agent inbox ------------------------------------------------------------


def test_agent_inbox_mention_branch_reads_deliveries(conn):
    result = mentions.send(conn, task_id="T1", sender="pm", body="请看接口",
                           mentions=["qa", "dev"])

    for role in ("qa", "dev"):
        items = agent_inbox.items(conn, role, "T1")
        assert [i["kind"] for i in items] == ["mention"]
        assert "请看接口" in items[0]["text"]
        assert agent_inbox.unread_count(conn, role, "T1") == 1

    # Reading (delivery state) removes the mention from the inbox; the activity
    # payload target no longer decides visibility.
    qa_delivery = next(
        d for d in _deliveries(conn, result["activity_id"]) if d["role_slug"] == "qa")
    mentions.mark(conn, qa_delivery["id"], "read", by="qa")
    assert agent_inbox.items(conn, "qa", "T1") == []
    assert agent_inbox.unread_count(conn, "qa", "T1") == 0
    assert agent_inbox.unread_count(conn, "dev", "T1") == 1


# --- backfill ---------------------------------------------------------------


def _raw_mention(conn, *, role_slug, target, created_at=OLD, recipients=None):
    payload = {"target": target, "message": "legacy"}
    if recipients is not None:
        payload["recipients"] = recipients
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES ('T1',?,'mention',?,?)",
        (role_slug, json.dumps(payload), created_at))
    conn.commit()
    return int(cur.lastrowid)


def test_backfill_derives_human_and_role_state_idempotently(conn):
    human_id = _raw_mention(conn, role_slug="dev", target="human",
                            created_at=_iso(datetime(2026, 1, 1, tzinfo=timezone.utc)))
    # Later human reply answers the @human mention.
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES ('T1','human','comment',?,?)",
        (json.dumps({"body": "答"}),
         _iso(datetime(2026, 1, 1, 1, tzinfo=timezone.utc))))
    unread_human_id = _raw_mention(
        conn, role_slug="pm", target="human",
        created_at=_iso(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    role_id = _raw_mention(conn, role_slug="pm", target="qa", created_at=OLD)
    conn.commit()

    conn.execute("DELETE FROM settings WHERE key='schema.mention_deliveries_backfill_v1'")
    assert mentions.backfill(conn) == 3

    states = {(d["activity_id"], d["role_slug"]): d["state"]
              for d in _deliveries(conn)}
    assert states[(human_id, "human")] == "answered"
    assert states[(unread_human_id, "human")] == "read"
    assert states[(role_id, "qa")] == "read"

    # Re-run with the marker cleared: unique key prevents duplicates.
    conn.execute("DELETE FROM settings WHERE key='schema.mention_deliveries_backfill_v1'")
    assert mentions.backfill(conn) == 0
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM mention_deliveries").fetchone()["n"] == 3


def test_backfill_handles_recipients_list_without_duplicates(conn):
    activity_id = _raw_mention(conn, role_slug="pm", target="qa",
                               recipients=["qa", "dev"])
    conn.execute("DELETE FROM settings WHERE key='schema.mention_deliveries_backfill_v1'")
    assert mentions.backfill(conn) == 2
    assert {d["role_slug"] for d in _deliveries(conn, activity_id)} == {"qa", "dev"}


# --- thread replies (ticket 05) --------------------------------------------


def test_reply_creates_new_activity_with_thread_ids_and_keeps_parent(conn):
    parent = mentions.send(conn, task_id="T1", sender="pm", body="请会签",
                           mentions=["qa", "dev"])
    parent_row = conn.execute(
        "SELECT * FROM activities WHERE id=?", (parent["activity_id"],)).fetchone()
    parent_payload_before = json.loads(parent_row["payload_json"])

    result = mentions.reply(
        conn, activity_id=parent["activity_id"], sender="qa",
        body="收到，已确认", mentions=["pm"])

    assert result["activity_id"] != parent["activity_id"]
    assert result["activity_id"] > parent["activity_id"]
    payload = json.loads(_last_activity(conn)["payload_json"])
    assert payload["thread_id"] == str(parent["activity_id"])
    assert payload["reply_to"] == str(parent["activity_id"])
    assert payload["message"] == "收到，已确认"
    assert payload["recipients"] == ["pm"]

    # The parent message is append-only: never mutated or copied.
    parent_row = conn.execute(
        "SELECT * FROM activities WHERE id=?", (parent["activity_id"],)).fetchone()
    assert json.loads(parent_row["payload_json"]) == parent_payload_before


def test_reply_defaults_to_parent_sender_when_no_explicit_mention(conn):
    parent = mentions.send(conn, task_id="T1", sender="pm", body="请会签",
                           mentions=["qa", "dev"])

    result = mentions.reply(
        conn, activity_id=parent["activity_id"], sender="qa", body="已完成")

    assert result["recipients"] == ["pm"]
    deliveries = _deliveries(conn, result["activity_id"])
    assert {d["role_slug"]: d["state"] for d in deliveries} == {"pm": "pending"}


def test_reply_explicit_mentions_win_and_are_deduped(conn):
    parent = mentions.send(conn, task_id="T1", sender="pm", body="请会签",
                           mentions=["qa", "dev"])

    result = mentions.reply(
        conn, activity_id=parent["activity_id"], sender="qa",
        body="@dev @dev：补充说明", mentions=["dev", "dev", "pm"])

    assert result["recipients"] == ["dev", "pm"]
    assert {d["role_slug"] for d in _deliveries(conn, result["activity_id"])} == {
        "dev", "pm"}


def test_unaddressed_thread_participant_is_not_woken_and_has_no_new_unread(conn):
    parent = mentions.send(conn, task_id="T1", sender="pm", body="请会签",
                           mentions=["qa", "dev"])
    # Both participants have the parent message unread.
    assert agent_inbox.unread_count(conn, "qa", "T1") == 1
    assert agent_inbox.unread_count(conn, "dev", "T1") == 1

    reply = mentions.reply(
        conn, activity_id=parent["activity_id"], sender="qa",
        body="回复 pm", mentions=["pm"])

    assert _deliveries(conn, reply["activity_id"]) and {
        d["role_slug"] for d in _deliveries(conn, reply["activity_id"])} == {"pm"}
    # dev is a thread participant but was not addressed: no new delivery, no
    # extra unread entry beyond the parent.
    assert agent_inbox.unread_count(conn, "dev", "T1") == 1
    dev_items = agent_inbox.items(conn, "dev", "T1")
    assert [item["id"] for item in dev_items] == [parent["activity_id"]]


def test_nested_reply_keeps_root_thread_id(conn):
    root = mentions.send(conn, task_id="T1", sender="pm", body="根消息",
                         mentions=["qa"])
    first = mentions.reply(conn, activity_id=root["activity_id"], sender="qa",
                           body="回复 1")
    second = mentions.reply(conn, activity_id=first["activity_id"], sender="pm",
                            body="回复 2")

    payload = json.loads(_last_activity(conn)["payload_json"])
    assert payload["thread_id"] == str(root["activity_id"])
    assert payload["reply_to"] == str(first["activity_id"])


def test_timeline_exposes_thread_relation_for_new_and_legacy_rows(conn):
    parent = mentions.send(conn, task_id="T1", sender="pm", body="根消息",
                           mentions=["qa", "dev"])
    reply = mentions.reply(conn, activity_id=parent["activity_id"], sender="qa",
                           body="线程回复")
    # A legacy row that only carries reply_to (no thread_id) must still be
    # grouped under the same thread by the read model.
    cur = conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES ('T1','dev','mention',?,?)",
        (json.dumps({"target": "qa", "message": "旧回复",
                     "reply_to": str(parent["activity_id"])}), OLD))
    legacy_id = int(cur.lastrowid)
    # A decision answer reuses reply_to for a decision id, not an activity.
    conn.execute(
        "INSERT INTO activities (task_id, role_slug, kind, payload_json, created_at) "
        "VALUES ('T1','human','mention',?,?)",
        (json.dumps({"target": "qa", "message": "答复决策",
                     "reply_to": "dec-xyz"}), OLD))
    conn.commit()

    entries = {e["key"]: e for e in tasks_service.timeline(conn, "T1")}
    parent_entry = entries[f"activity-{parent['activity_id']}"]
    reply_entry = entries[f"activity-{reply['activity_id']}"]
    legacy_entry = entries[f"activity-{legacy_id}"]

    assert parent_entry["thread_id"] is None
    assert reply_entry["thread_id"] == str(parent["activity_id"])
    assert reply_entry["reply_to"] == str(parent["activity_id"])
    assert legacy_entry["thread_id"] == str(parent["activity_id"])
    assert legacy_entry["reply_to"] == str(parent["activity_id"])
    # Decision replies keep the legacy payload but are not shown as threads.
    decision_entry = next(
        e for e in tasks_service.timeline(conn, "T1")
        if e["payload"].get("message") == "答复决策")
    assert decision_entry["thread_id"] is None
    assert decision_entry["reply_to"] is None


# --- outbox / scheduler -----------------------------------------------------


def _due(conn, now):
    return mentions.process_due(conn, now=now, orchestrator=None, db_path=None)


def test_outbox_retries_with_backoff_then_raises_l3_ops(conn, monkeypatch):
    from anvil import config
    from anvil.services import human_todos

    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(config, "MENTION_DELIVERY_BACKOFF", (30, 120, 600))

    result = mentions.send(conn, task_id="T1", sender="pm", body="请处理",
                           mentions=["ghost"])
    delivery_id = _deliveries(conn, result["activity_id"])[0]["id"]
    base = datetime(2026, 2, 1, tzinfo=timezone.utc)

    _due(conn, _iso(base))
    row = _deliveries(conn)[0]
    assert row["state"] == "notified"
    assert row["attempts"] == 1
    assert row["next_attempt_at"] == _iso(base + timedelta(seconds=30))

    _due(conn, _iso(base + timedelta(seconds=31)))
    row = _deliveries(conn)[0]
    assert row["attempts"] == 2
    assert row["next_attempt_at"] == _iso(base + timedelta(seconds=151))

    _due(conn, _iso(base + timedelta(seconds=152)))
    row = _deliveries(conn)[0]
    assert row["state"] == "undeliverable"
    assert row["attempts"] == 3
    assert row["resolved_at"] is not None
    todos = human_todos.list_todos(conn)
    assert len(todos) == 1
    assert todos[0].kind.value == "l3_ops"
    assert todos[0].object_id == mentions.ops_target_id("T1", "ghost")
    assert todos[0].context["delivery_id"] == delivery_id
    assert "ghost" in todos[0].title


def test_outbox_wakes_due_delivery_and_marks_it_woken(conn, monkeypatch):
    from anvil.services import mention_wake

    calls = []

    def fake_wake(conn, orchestrator, db_path, task, target, message, sender, wf,
                  **kwargs):
        calls.append((task["id"], target, message, sender))
        return True

    monkeypatch.setattr(mention_wake, "wake_mentioned_role", fake_wake)
    result = mentions.send(conn, task_id="T1", sender="pm", body="请处理",
                           mentions=["qa"])

    report = mentions.process_due(
        conn, now=_iso(datetime(2026, 3, 1, tzinfo=timezone.utc)),
        orchestrator=object(), db_path="db")
    assert calls == [("T1", "qa", "请处理", "pm")]
    assert report["woken"] == 1
    assert _deliveries(conn, result["activity_id"])[0]["state"] == "woken"


def test_outbox_leaves_future_and_human_deliveries_alone(conn, monkeypatch):
    from anvil.services import mention_wake

    monkeypatch.setattr(
        mention_wake, "wake_mentioned_role",
        lambda *a, **k: pytest.fail("should not wake"))
    mentions.send(conn, task_id="T1", sender="pm", body="hi", mentions=["human"])
    result = mentions.send(conn, task_id="T1", sender="pm", body="later",
                           mentions=["qa"])
    conn.execute(
        "UPDATE mention_deliveries SET next_attempt_at=? WHERE activity_id=?",
        ("2099-01-01T00:00:00+00:00", result["activity_id"]))
    conn.commit()

    report = mentions.process_due(
        conn, now=_iso(datetime(2026, 3, 1, tzinfo=timezone.utc)),
        orchestrator=object(), db_path="db")
    assert report["attempted"] == 0


# --- L3 ops aggregation / resolution per target -----------------------------


def _open_l3(conn):
    from anvil.services import human_todos

    return [t for t in human_todos.list_open(conn, kinds=["l3_ops"])
            if t.object_type == "mention_delivery"]


def test_repeated_failed_mentions_aggregate_one_l3_card_per_target(
        conn, monkeypatch):
    from anvil import config
    from anvil.services import human_todos

    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 1)
    mentions.send(conn, task_id="T1", sender="pm", body="第一次",
                  mentions=["ghost"])
    _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))
    first_todo = _open_l3(conn)
    assert len(first_todo) == 1

    second = mentions.send(conn, task_id="T1", sender="pm", body="第二次",
                           mentions=["ghost"])
    _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))
    second_delivery = _deliveries(conn, second["activity_id"])[0]

    open_todos = _open_l3(conn)
    assert len(open_todos) == 1
    todo = open_todos[0]
    assert todo.id == first_todo[0].id
    assert todo.context["role_slug"] == "ghost"
    assert todo.context["delivery_id"] == second_delivery["id"]
    assert set(todo.context["delivery_ids"]) == {
        d["id"] for d in _deliveries(conn)}
    assert human_todos.list_open(conn, kinds=["l1_gate", "l2_request"]) == []


def test_aggregated_card_supersedes_legacy_per_delivery_cards(
        conn, monkeypatch):
    from anvil import config
    from anvil.services import human_todos

    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 1)
    first = mentions.send(conn, task_id="T1", sender="pm", body="第一次",
                          mentions=["ghost"])
    _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))
    first_delivery_id = _deliveries(conn, first["activity_id"])[0]["id"]
    legacy = human_todos.upsert(
        conn, "mention_delivery", first_delivery_id, "repair", "l3_ops",
        source="mention_delivery", blocking=False, title="legacy per-delivery",
        context={"delivery_id": first_delivery_id, "task_id": "T1",
                 "role_slug": "ghost"},
        task_id="T1", provenance="mention_delivery")

    mentions.send(conn, task_id="T1", sender="pm", body="第二次",
                  mentions=["ghost"])
    _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))

    open_todos = _open_l3(conn)
    assert len(open_todos) == 1
    assert open_todos[0].object_id != first_delivery_id
    assert human_todos.get(conn, legacy.id).state is (
        human_todos.HumanTodoState.RESOLVED)


def test_successful_delivery_resolves_target_l3_card(conn, monkeypatch):
    from anvil import config
    from anvil.services import human_todos, mention_wake

    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 1)
    mentions.send(conn, task_id="T1", sender="pm", body="第一次",
                  mentions=["ghost"])
    _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))
    card = _open_l3(conn)[0]

    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug, display_name, home_path, created_at, "
        "updated_at, enabled) VALUES ('ghost','Ghost','agents/ghost',?,?,1)",
        (now, now))
    conn.commit()
    monkeypatch.setattr(
        mention_wake, "wake_mentioned_role", lambda *a, **k: True)
    mentions.send(conn, task_id="T1", sender="pm", body="重试成功",
                  mentions=["ghost"])
    report = _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))

    assert report["woken"] == 1
    assert _open_l3(conn) == []
    assert human_todos.get(conn, card.id).state is (
        human_todos.HumanTodoState.RESOLVED)


def test_multi_recipient_failures_get_one_card_each_and_withdraw_resolves_all(
        conn, monkeypatch):
    from anvil import config
    from anvil.services import human_todos

    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 1)
    result = mentions.send(
        conn, task_id="T1", sender="pm", body="请处理",
        mentions=["ghost", "ghost2"])
    _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))

    open_todos = _open_l3(conn)
    assert {t.context["role_slug"] for t in open_todos} == {"ghost", "ghost2"}
    assert len(open_todos) == 2

    tasks_service.withdraw_mention(conn, result["activity_id"], actor="pm")

    assert _open_l3(conn) == []
    for todo in open_todos:
        assert human_todos.get(conn, todo.id).state is (
            human_todos.HumanTodoState.RESOLVED)


def test_one_recipient_success_keeps_other_targets_card(conn, monkeypatch):
    from anvil import config
    from anvil.services import mention_wake

    monkeypatch.setattr(config, "MENTION_DELIVERY_MAX_ATTEMPTS", 1)
    now = now_iso()
    conn.execute(
        "INSERT INTO roles (slug, display_name, home_path, created_at, "
        "updated_at, enabled) VALUES ('ghost2','Ghost2','agents/ghost2',?,?,1)",
        (now, now))
    conn.commit()

    def fake_wake(conn, orchestrator, db_path, task, target, message, sender,
                  wf, **kwargs):
        return target == "ghost2"

    monkeypatch.setattr(mention_wake, "wake_mentioned_role", fake_wake)
    mentions.send(conn, task_id="T1", sender="pm", body="请处理",
                  mentions=["ghost", "ghost2"])
    _due(conn, _iso(datetime(2026, 2, 1, tzinfo=timezone.utc)))

    open_todos = _open_l3(conn)
    assert {t.context["role_slug"] for t in open_todos} == {"ghost"}


@pytest.mark.parametrize("woke", [True, False])
def test_concurrent_outbox_wake_respects_withdrawal(conn, monkeypatch, woke):
    from anvil.services import mention_wake

    mentions.send(conn, task_id="T1", sender="pm", body="请处理", mentions=["qa"])
    activity_id = _deliveries(conn)[0]["activity_id"]
    attempts = []

    def wake(*args, **kwargs):
        if not attempts:
            attempts.append("first")
            attempts.append(_due(conn, OLD)["attempted"])
            mentions.suppress_for_activity(conn, activity_id, by="pm")
            conn.commit()
        else:
            attempts.append("duplicate")
        return woke

    monkeypatch.setattr(mention_wake, "wake_mentioned_role", wake)
    report = _due(conn, OLD)
    assert attempts == ["first", 0]
    assert not report["woken"] and not report["retried"]
    row = _deliveries(conn)[0]
    assert row["state"] == "suppressed" and row["next_attempt_at"] is None
    assert row["attempts"] == 0


def test_outbox_due_retry_precedes_new_arrivals(conn, monkeypatch):
    from anvil.services import mention_wake

    calls = []

    def wake(*args, **kwargs):
        calls.append(args[5])
        return True

    monkeypatch.setattr(mention_wake, "wake_mentioned_role", wake)
    mentions.send(conn, task_id="T1", sender="pm", body="已到期", mentions=["qa"])
    conn.execute("UPDATE mention_deliveries SET next_attempt_at=?", (OLD,))
    mentions.send(conn, task_id="T1", sender="pm", body="刚收到", mentions=["dev"])
    mentions.process_due(conn, limit=1)
    assert calls == ["已到期"]


def test_abandoned_delivery_claim_expires_without_spending_a_retry(conn, monkeypatch):
    from anvil.services import mention_wake

    mentions.send(conn, task_id="T1", sender="pm", body="稍后处理", mentions=["qa"])
    row = _deliveries(conn)[0]
    lease = mentions.claim_wake(conn, row["id"], OLD)
    conn.commit()
    assert _due(conn, OLD)["attempted"] == 0
    assert _deliveries(conn)[0]["attempts"] == 0
    monkeypatch.setattr(mention_wake, "wake_mentioned_role", lambda *a, **kw: True)
    assert _due(conn, lease)["woken"] == 1
    assert not mentions.release_wake(conn, row["id"], lease)
    assert _deliveries(conn)[0]["attempts"] == 1
