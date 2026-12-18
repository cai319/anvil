"""#493: generated v1.8x state-machine / readiness docs and drift checks."""
from __future__ import annotations

from pathlib import Path

from anvil import status_vocab
from anvil.services import readiness
from scripts import state_machine_docs

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent


def test_persisted_states_and_derived_readiness_are_taken_from_single_sources():
    doc = state_machine_docs.render_document()
    # Persisted minimal states are rendered from status_vocab constants.
    for state in status_vocab.WORKFLOW_STATUSES:
        assert f"`{state}`" in doc
    for state in status_vocab.WORKFLOW_STEP_STATUSES:
        assert f"`{state}`" in doc
    for state in status_vocab.CYCLE_STATUSES:
        assert f"`{state}`" in doc
    for state in status_vocab.SPLIT_PLAN_STATUSES:
        assert f"`{state}`" in doc
    # Derived readiness vocabulary is rendered from the readiness oracle.
    for reason in readiness.BLOCKED_REASONS:
        assert f"| `{reason}` |" in doc
    assert set(readiness.BLOCKED_REASONS) == {
        "dependency", "failed_dependency", "lane_barrier", "cycle_gate",
        "retry_backoff", "awaiting_human", "role_busy", "runtime_busy",
        "budget",
    }
    assert "ready" in doc.lower()


def test_state_machine_doc_never_persists_ready_or_blocked_as_states():
    doc = state_machine_docs.render_document()
    # The persisted-state table rows must not list ready/blocked as persisted
    # values; they live only in the derived readiness section.
    for row in doc.splitlines():
        if "| Slice |" in row or "| Workflow |" in row or "| Cycle |" in row:
            assert "`ready`" not in row
            assert "`blocked`" not in row
    assert "派生 readiness" in doc
    assert "不落库" in doc
    assert "Workflow 仅在全部 Slice 为完成终态" in doc


def test_state_machine_doc_documents_canonical_writers_and_transitions():
    doc = state_machine_docs.render_document()
    assert "anvil.services.workflow_state.transition_step" in doc
    assert "anvil.services.cycle_split_plan.publish_split_plan" in doc
    assert "### workflow" in doc
    assert "### workflow_step" in doc
    assert "### cycle" in doc
    assert "### cycle_split_plan" in doc
    assert "pending` | `running" in doc


def test_write_and_check_documents_detects_drift(tmp_path):
    docs = state_machine_docs.render_documents(ROOT)
    assert state_machine_docs.check_documents(docs, tmp_path) != []
    state_machine_docs.write_documents(docs, tmp_path)
    assert state_machine_docs.check_documents(docs, tmp_path) == []
    target = tmp_path / "docs/state-machine.md"
    target.write_text(target.read_text(encoding="utf-8") + "\nmanual\n",
                      encoding="utf-8")
    problems = state_machine_docs.check_documents(docs, tmp_path)
    assert any("state-machine.md" in problem for problem in problems)


def test_committed_state_machine_doc_is_in_sync_and_linked():
    docs = state_machine_docs.render_documents(ROOT)
    assert state_machine_docs.check_documents(docs, ROOT) == [], (
        "docs/state-machine.md drifted; run dev/.venv/bin/python "
        "dev/scripts/gen_state_machine_docs.py")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/state-machine.md" in readme
    compat = (ROOT / "docs/compatibility-v1.8x.md").read_text(encoding="utf-8")
    assert "state-machine.md" in compat
