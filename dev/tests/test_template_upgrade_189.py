"""Offline v1 template staging never edits published or original draft rows."""
import json

import pytest

from anvil.db import connect
from anvil.services import board, roles, templates
from anvil.services.template_upgrade_189 import inspect_template_pins, prepare_templates


@pytest.fixture
def conn(tmp_path):
    db = connect(str(tmp_path / "templates.db"))
    try:
        yield db
    finally:
        db.close()


def create(conn):
    return templates.create_template(
        conn, "not-for-logs", layout={"A": {"x": 1, "y": 2}},
        definition={
            "schema_version": 1,
            "role_slots": [{"key": "owner", "label": "sensitive"}],
            "steps": [{"id": "A", "title": "work", "role_slot": "owner",
                       "kind": "task", "depends_on": []}],
        })["id"]


@pytest.mark.parametrize("publish", [False, True])
def test_append_reversible_draft(conn, publish):
    tid = create(conn)
    if publish:
        templates.publish(conn, tid)
    original = templates.get_version(conn, tid, 1)
    before = conn.total_changes
    publication = {"published_review": publish,
                   "published_reasons": ["published_v1"] if publish else []}
    assert prepare_templates(conn, apply=False) == [
        {"template_id": tid, "version": 1, "status": "ready", "reasons": [], **publication}]
    assert conn.total_changes == before
    conn.execute("BEGIN")
    assert prepare_templates(conn, apply=True) == [
        {"template_id": tid, "version": 1, "draft_version": 2,
         "status": "staged", "reasons": [], **publication}]
    current = templates.get_template(conn, tid)
    assert current["published_version"] == (1 if publish else None)
    assert current["draft"]["definition"]["schema_version"] == 2
    assert current["draft"]["layout"] == original["layout"]
    assert current["draft"]["revision"] > original["revision"]
    assert templates.get_version(conn, tid, 1) == original
    staged = conn.total_changes
    repeat, = prepare_templates(conn, apply=True)
    assert repeat == {"template_id": tid, "version": 2, "status": "skipped",
                      "reasons": ["already_v2"], **publication}
    assert conn.total_changes == staged
    conn.rollback()
    assert templates.get_version(conn, tid, 2) is None
    assert templates.get_version(conn, tid, 1) == original


def test_historical_publication_is_still_selectable_after_v2_publish(conn):
    tid = create(conn)
    templates.publish(conn, tid)
    templates.migrate_template_to_v2(conn, tid)
    before = conn.total_changes
    row, = prepare_templates(conn, apply=False)
    assert row["published_review"] and row["published_reasons"] == ["published_v1"]
    assert templates._published_version(conn, tid)[1]["definition"]["schema_version"] == 1
    assert conn.total_changes == before
    templates.publish(conn, tid)
    row, = prepare_templates(conn, apply=False)
    assert not row["published_review"] and not row["published_reasons"]
    assert row["reasons"] == ["already_v2"]
    assert templates._published_version(conn, tid, 1)[1]["definition"]["schema_version"] == 1
    assert row["historical_risks"] == {"historical_v1": 1}
    conn.execute("UPDATE workflow_template_versions SET definition_hash='bad' WHERE version=1")
    before = conn.total_changes
    row, = prepare_templates(conn, apply=True)
    assert row["historical_risks"] == {"historical_unresolved": 1}
    assert conn.total_changes == before


@pytest.fixture
def published_for_task(conn):
    tid = create(conn)
    templates.publish(conn, tid)
    conn.execute("INSERT INTO tasks(id,title,status,created_at,updated_at) "
                 "VALUES ('T1','sample','todo','now','now')")
    roles.create(conn, slug="developer", display_name="dev", definition={})
    return tid


def test_live_template_pins_survive_republication_until_consumers_finish(conn, published_for_task):
    tid = published_for_task
    templates.set_plan_seed(conn, "T1", tid, None)
    templates.apply_to_task(conn, "T1", tid, None, {"owner": "developer"})
    templates.migrate_template_to_v2(conn, tid)
    templates.publish(conn, tid)
    assert not prepare_templates(conn, apply=False)[0]["published_review"]
    before = conn.total_changes
    assert inspect_template_pins(conn) == {"task_v1": 1, "workflow_v1": 1}
    assert conn.total_changes == before
    conn.execute("UPDATE workflows SET status='terminated'")
    assert inspect_template_pins(conn) == {"task_v1": 1}
    conn.execute("UPDATE tasks SET status='done'")
    assert inspect_template_pins(conn) == {}
    conn.execute("UPDATE workflows SET status='running', template_version=NULL")
    assert inspect_template_pins(conn) == {"workflow_unresolved": 1}
    conn.execute("UPDATE workflows SET template_id=NULL")
    assert inspect_template_pins(conn) == {}


@pytest.mark.parametrize("seed_only", [False, True])
def test_pending_workflow_retains_old_template_until_approval(conn, published_for_task, seed_only):
    tid = published_for_task
    draft = templates.apply_to_task(conn, "T1", tid, None,
                                    {"owner": "developer"}, mode="draft")["draft"]
    templates.migrate_template_to_v2(conn, tid)
    templates.publish(conn, tid)
    if seed_only:
        tree = draft["tree"]
        del tree["template"]
        tree["template_seed"] = {"template_id": tid, "version": 1}
        conn.execute("UPDATE board_drafts SET tree_json=?", (json.dumps(tree),))
        conn.commit()
    before = conn.total_changes
    assert inspect_template_pins(conn) == {"draft_v1": 1}
    assert conn.total_changes == before
    board.approve(conn, [draft["id"]])
    assert inspect_template_pins(conn) == {"workflow_v1": 1}


def test_pending_workflow_prefers_direct_template_and_excludes_other_kinds(conn, published_for_task):
    tid = published_for_task
    templates.set_plan_seed(conn, "T1", tid, None)
    templates.migrate_template_to_v2(conn, tid)
    templates.publish(conn, tid)
    templates.apply_to_task(conn, "T1", tid, None, {"meeple_owner": "developer"}, mode="draft")
    templates.clear_plan_seed(conn, "T1")
    assert inspect_template_pins(conn) == {}
    conn.execute("UPDATE board_drafts SET tree_json='bad json'")
    assert inspect_template_pins(conn) == {"draft_unresolved": 1}
    conn.execute("UPDATE board_drafts SET kind='tasks'")
    assert inspect_template_pins(conn) == {}


def test_seed_uses_schema_of_resolved_publication_and_counts_broken_refs(conn):
    tid = create(conn)
    v2 = templates.migrate_template_to_v2(conn, tid)["draft"]["definition"]
    current = templates.create_template(conn, "v2", definition=v2)["id"]
    templates.publish(conn, current)
    seeds = [{"template_id": current, "version": 1}, {"template_id": current},
             {"template_id": tid, "version": 2}, {"template_id": "missing"},
             {"template_id": current, "version": 99}, {}, None]
    conn.executemany("INSERT INTO tasks(id,title,status,plan_seed_json,created_at,updated_at) "
                     "VALUES (?, 'sample','todo',?,'now','now')",
                     [(str(i), json.dumps(seed)) for i, seed in enumerate(seeds)]
                     + [("damaged", "bad json")])
    before = conn.total_changes
    assert inspect_template_pins(conn) == {"task_unresolved": 4}
    assert conn.total_changes == before
    conn.execute("UPDATE workflow_template_versions SET definition_hash='bad' "
                 "WHERE template_id=?", (current,))
    assert inspect_template_pins(conn) == {"task_unresolved": 6}


def test_archive_still_has_a_resolvable_publication_but_cannot_be_staged(conn):
    tid = create(conn)
    templates.publish(conn, tid)
    templates.archive_template(conn, tid)
    conn.execute("BEGIN")
    before = conn.total_changes
    assert templates._published_version(conn, tid)[1]["definition"]["schema_version"] == 1
    row, = prepare_templates(conn, apply=True)
    assert row["status"] == "skipped" and row["reasons"] == ["archived"]
    assert row["published_review"] and row["published_reasons"] == ["published_v1"]
    assert conn.total_changes == before


@pytest.mark.parametrize("source,reason", [
    ({}, "invalid_source"),
    ({"schema_version": True}, "invalid_source"),
    ({"schema_version": 2}, "invalid_v2"),
])
def test_malformed_definition_requires_review_even_with_a_matching_hash(conn, source, reason):
    tid = create(conn)
    templates.publish(conn, tid)
    conn.execute("UPDATE workflow_template_versions SET definition_json=?, definition_hash=?",
                 (json.dumps(source), templates._definition_hash(source)))
    before = conn.total_changes
    row, = prepare_templates(conn, apply=True)
    assert row["status"] == "review" and row["published_reasons"] == [reason]
    assert conn.total_changes == before


@pytest.mark.parametrize("damage,reason", [
    ("UPDATE workflow_templates SET published_version=99", "version_conflict"),
    ("UPDATE workflow_template_versions SET state='draft' WHERE version=1", "version_conflict"),
    ("UPDATE workflow_template_versions SET definition_hash='bad' WHERE version=1", "hash_mismatch"),
    ("UPDATE workflow_template_versions SET definition_json='bad' WHERE version=1", "invalid_source"),
])
def test_damaged_publication_not_hidden_by_valid_draft(conn, damage, reason):
    tid = create(conn)
    templates.publish(conn, tid)
    templates.migrate_template_to_v2(conn, tid)
    conn.execute(damage)
    before = conn.total_changes
    row, = prepare_templates(conn, apply=True)
    assert row["published_review"] and row["published_reasons"] == [reason]
    assert conn.total_changes == before


def test_published_rule_inventory_survives_draft_without_disclosing_content(conn):
    tid = create(conn)
    source = templates.get_version(conn, tid, 1)["definition"]
    candidate = templates.migrate_template_to_v2(conn, tid)["draft"]["definition"]
    # Simulate a v1 import with policy fields a structural v2 draft omitted.
    source["feedback_rules"] = [{"title": "private-rule"}] * 2
    source["verification"] = [{"verifier_slot": "owner"}]
    source["steps"][0]["loop"] = {
        "entry": ["private-input"] * 3, "acceptance": ["private-result"] * 4,
        "body": [{"id": "private-step", "contract": "private-contract"}]}
    conn.execute("UPDATE workflow_template_versions SET definition_json=?, definition_hash=?, "
                 "state='published' WHERE version=1",
                 (json.dumps(source), templates._definition_hash(source)))
    conn.execute("UPDATE workflow_templates SET published_version=1")
    before = conn.total_changes
    row, = prepare_templates(conn, apply=True)
    assert row["published_review"] and "published_v1" in row["published_reasons"]
    assert row["published_counts"] == {
        "feedback_rules": 2, "verification": 1, "step_loop": 1,
        "loop_entry": 3, "loop_acceptance": 4, "loop_body": 1, "contract": 1}
    assert "private-" not in json.dumps(row)
    assert templates.get_template(conn, tid)["draft"]["definition"] == candidate
    assert conn.total_changes == before


def test_nested_loop_conditions_and_contracts_in_draft_are_counted_without_content(conn):
    tid = create(conn)
    source = templates.get_version(conn, tid, 1)["definition"]
    source["steps"][0]["loop"] = {
        "entry": ["private gate"] * 3, "acceptance": ["private result"] * 4,
        "body": [{"entry": ["private input"] * 5, "acceptance": ["private output"] * 12,
                  "verification_contract": {"details": "private verifier"}}],
    }
    source["loop"] = {"verify": {"entry": ["private phase"], "acceptance": ["private check"] * 2,
                                 "evidence_requirements": ["private evidence"],
                                 "contract": "private contract"}}
    conn.execute("UPDATE workflow_template_versions SET definition_json=?,definition_hash=?",
                 (json.dumps(source), templates._definition_hash(source)))
    before = conn.total_changes
    row, = prepare_templates(conn, apply=True)
    assert row["status"] == "review" and not row["published_review"]
    assert row["draft_counts"] == {
        "step_loop": 1, "loop_body": 1, "loop_entry": 3, "loop_acceptance": 4,
        "loop_step_entry": 6, "loop_step_acceptance": 14,
        "contract": 1, "verification_contract": 1, "evidence_contract": 1,
        "unsupported_definition": 1}
    assert "private" not in json.dumps(row)
    assert conn.total_changes == before


def test_ambiguous_or_damaged_sources_never_modified(conn):
    archived, unsafe, damaged, orphan, malformed = [create(conn) for _ in range(5)]
    templates.archive_template(conn, archived)
    source = templates.get_version(conn, unsafe, 1)["definition"]
    source["steps"][0]["contract"] = {"secret": "restricted"}
    source["verification"] = [{"verifier_slot": "owner"}]
    templates.save_draft(conn, unsafe, definition=source)
    conn.execute("UPDATE workflow_template_versions SET definition_hash='broken' "
                 "WHERE template_id=?", (damaged,))
    conn.execute("UPDATE workflow_template_versions SET definition_json='bad' "
                 "WHERE template_id=?", (malformed,))
    conn.execute("UPDATE workflow_templates SET draft_version=3 WHERE id=?", (orphan,))
    before = conn.total_changes
    rows = prepare_templates(conn, apply=True)
    assert conn.total_changes == before
    assert {row["template_id"]: row["reasons"] for row in rows} == {
        archived: ["archived"], unsafe: ["contract", "verification"],
        damaged: ["hash_mismatch"], orphan: ["version_conflict"],
        malformed: ["invalid_source"],
    }
    assert {row["template_id"] for row in rows if row["status"] == "skipped"} == {archived}
    for secret in ("restricted", "sensitive", "owner", "not-for-logs"):
        assert secret not in json.dumps(rows)


def test_require_caller_owned_transaction(conn):
    create(conn)
    with pytest.raises(ValueError, match="outer transaction"):
        prepare_templates(conn, apply=True)


def test_interactive_conversion_preserves_old_draft_and_layout(conn):
    tid = create(conn)
    before = templates.get_version(conn, tid, 1)
    result = templates.migrate_template_to_v2(conn, tid, base_revision=before["revision"])
    assert result["draft_version"] == 2
    assert result["draft"]["layout"] == before["layout"]
    assert templates.get_version(conn, tid, 1) == before


def test_interactive_conversion_rejects_unrepresentable_loop(conn):
    from anvil.util import ConflictError

    tid = create(conn)
    source = templates.get_version(conn, tid, 1)["definition"]
    source["steps"][0]["loop"] = {"body": [{"id": "verify"}]}
    templates.save_draft(conn, tid, source)
    before = templates.get_version(conn, tid, 1)
    with pytest.raises(ConflictError, match="loop"):
        templates.migrate_template_to_v2(conn, tid)
    assert templates.get_template(conn, tid)["draft"] == before


def test_structural_preview_exposes_policy_loss_and_never_guesses_roles(conn):
    tid = create(conn)
    definition = templates.get_version(conn, tid, 1)["definition"]
    definition.update(feedback_rules=[{"text": "private"}] * 2,
                      verification=[{"verifier_slot": "owner"}])
    definition["steps"][0]["contract"] = {"private": True}

    def preview():
        conn.execute("UPDATE workflow_template_versions SET definition_json=?,definition_hash=?",
                     (json.dumps(definition), templates._definition_hash(definition)))
        before = conn.total_changes
        row, = prepare_templates(conn, apply=True)
        assert row["status"] == "review" and conn.total_changes == before
        assert "private" not in json.dumps(row)
        return row["preview"]

    assert preview() == {"role_mapping_unresolved": 1}
    slot = definition["role_slots"][0]
    slot["role"] = "private-author"
    assert preview() == {"recompiled": 1, "changed_feedback_rules": 2,
                         "changed_verification": 1, "changed_contract": 1}
    slot["bound_role"] = "private-other"
    assert preview() == {"role_mapping_unresolved": 1}


@pytest.mark.parametrize("legacy", [True, False])
def test_preview_compares_legacy_phases_and_nested_reviewers_without_granting_roles(conn, legacy):
    tid = create(conn)
    source = {
        "schema_version": 1,
        "role_slots": [{"key": "role_dev", "role": "dev", "label": "Developer"},
                       {"key": "role_qa", "role": "qa", "label": "QA"}],
        "steps": [{"id": "P", "kind": "plan_slices", "role_slot": "role_qa", "title": "Plan"}],
    }
    if legacy:
        source["loop"] = {
            "from": "P",
            "execute": {"role_slot": "role_dev", "contract": "private contract",
                        "evidence_requirements": ["private evidence"]},
            "verify": {"role_slot": "role_qa", "verification_contract": {"private": True}},
        }
    else:
        source["steps"].append({
            "id": "L", "title": "Loop", "depends_on": ["P"],
            "loop": {"loop_key": "LL", "concurrency": "serial", "cycles": {"from_step": "P"},
                     "body": [{"id": "build", "title": "Build", "role_slot": "role_dev",
                               "reviewer_slot": "role_qa"},
                              {"id": "check", "title": "Check", "role_slot": "role_qa",
                               "depends_on": ["build"]}]},
        })
        assert not templates._shape_issues(source, {})
    conn.execute("UPDATE workflow_template_versions SET definition_json=?,definition_hash=?",
                 (json.dumps(source), templates._definition_hash(source)))
    before = conn.total_changes
    row, = prepare_templates(conn, apply=True)
    assert row["status"] == "review" and conn.total_changes == before
    assert "private" not in json.dumps(row) and "role_qa" not in json.dumps(row)
    preview = row["preview"]
    assert preview["recompiled"] == 1
    if legacy:
        assert preview["changed_contract"] == 1
        assert preview["changed_evidence_contract"] == 1
        assert preview["changed_verification_contract"] == 1
        assert "changed_id" not in preview and "changed_role" not in preview
    else:
        assert preview == {"recompiled": 1, "changed_reviewer": 1}
