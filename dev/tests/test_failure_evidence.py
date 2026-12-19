"""Failure evidence shared by readiness and the read-only audit."""
from anvil.services import invariant_audit, readiness


def test_tied_shortest_path_preserves_edge_order_and_lexical_primary():
    rows = [
        {"slice_id": "s", "depends_on": ["right", "left"]},
        {"slice_id": "right", "depends_on": ["s", "z", "a"]},
        {"slice_id": "left", "depends_on": ["a"]},
        {"slice_id": "z", "status": "rejected"},
        {"slice_id": "a", "status": "failed"},
    ]
    for row in rows:
        row.setdefault("status", "pending")
    evidence = {"failed_dependencies": ["a", "z"],
                "dependency_path": ["s", "right", "a"]}
    verdict = readiness.evaluate(rows)["s"]
    assert verdict.object_id == "a"
    assert verdict.evidence == evidence
    violations = []
    invariant_audit._audit_failed_closure([], {"w": rows}, violations)
    assert violations[0]["object_id"] == "s"
    assert violations[0]["evidence"] == evidence


def test_recovering_ancestor_blocks_dispatch_but_is_not_a_terminal_failure():
    rows = [
        {"slice_id": "a", "status": "pending", "recovery_count": 1,
         "failure_reason": "retry"},
        {"slice_id": "b", "status": "approved", "depends_on": ["a"]},
        {"slice_id": "c", "status": "pending", "depends_on": ["b"]},
    ]
    verdict = readiness.evaluate(rows)["c"]
    assert verdict.reason == "failed_dependency"
    assert verdict.evidence["dependency_path"] == ["c", "b", "a"]
    violations = []
    invariant_audit._audit_failed_closure(
        [{"id": "w", "status": "done"}], {"w": rows}, violations)
    assert [(v["invariant"], v["object_id"]) for v in violations] == [
        ("dangling_pending", "a"), ("dangling_pending", "c")]
