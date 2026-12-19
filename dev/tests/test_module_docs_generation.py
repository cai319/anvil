"""Ticket #485: generated module architecture docs with drift checks."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import module_docs

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent


def _write(root: Path, rel: str, text: str = "") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _mini_tree(tmp_path: Path) -> Path:
    root = tmp_path
    _write(root, "dev/backend/anvil/__init__.py")
    _write(root, "dev/backend/anvil/core.py", "VALUE = 1\n")
    _write(root, "dev/backend/anvil/services/__init__.py")
    _write(
        root,
        "dev/backend/anvil/services/runner.py",
        "from .. import core\n\ndef run():\n    return core.VALUE\n",
    )
    _write(root, "dev/agentcli/anvil_cli/__init__.py")
    _write(
        root,
        "dev/agentcli/anvil_cli/main.py",
        "from anvil.services import runner\n",
    )
    return root


def _mini_registry():
    return {
        "version": 1,
        "modules": [
            {
                "id": "core",
                "title": "Core",
                "owner": "Platform",
                "interface": "Shared constants and schemas.",
                "invariants": ["Core stays dependency-free."],
                "description": "Core primitives.",
                "paths": ["backend/anvil/__init__.py", "backend/anvil/core.py"],
            },
            {
                "id": "services",
                "title": "Services",
                "owner": "Domain team",
                "interface": "Use-case orchestration.",
                "invariants": ["Transactions live in services."],
                "description": "Domain services.",
                "paths": ["backend/anvil/services"],
            },
            {
                "id": "cli",
                "title": "CLI",
                "owner": "CLI team",
                "interface": "anvil command entrypoint.",
                "invariants": ["Exit codes stay stable."],
                "description": "Command line client.",
                "paths": ["agentcli/anvil_cli"],
            },
        ],
    }


def test_registry_validation_checks_paths_coverage_and_fields(tmp_path):
    root = _mini_tree(tmp_path)
    registry = _mini_registry()
    assert module_docs.validate_registry(registry, root) == []

    _write(root, "dev/backend/anvil/orphan.py", "X = 1\n")
    problems = module_docs.validate_registry(registry, root)
    assert any("orphan.py" in problem for problem in problems)

    registry["modules"][0]["paths"].append("backend/anvil/missing.py")
    registry["modules"][0]["owner"] = ""
    problems = module_docs.validate_registry(registry, root)
    joined = "\n".join(problems)
    assert "missing.py" in joined
    assert "owner" in joined


def test_dependencies_are_computed_from_actual_imports(tmp_path):
    root = _mini_tree(tmp_path)
    registry = _mini_registry()
    deps = module_docs.compute_dependencies(registry, root)
    assert "core" in deps["services"]
    assert "services" in deps["cli"]
    # Direct dependency check: cli imports anvil.services, not anvil.core.
    assert deps["cli"] == ["services"]
    assert deps["core"] == []


def test_render_documents_include_owner_interface_invariants_and_dependencies(tmp_path):
    root = _mini_tree(tmp_path)
    registry = _mini_registry()
    docs = module_docs.render_documents(registry, root)
    assert "docs/ARCHITECTURE.md" in docs
    assert "docs/MODULES.md" in docs
    architecture = docs["docs/ARCHITECTURE.md"]
    assert "AUTO-GENERATED" in architecture
    assert "Platform" in architecture
    assert "Core stays dependency-free." in architecture
    assert "Services" in architecture and "Core" in architecture
    assert "Layering and import boundaries" in architecture
    assert "| 2 | services |" in architecture
    assert "Sanctioned legacy lazy imports" in architecture
    assert "State machine" in architecture
    modules = docs["docs/MODULES.md"]
    assert "Core" in modules
    assert "Shared constants and schemas." in modules
    assert "Candidate dependencies" not in modules
    assert "`services`" in modules
    assert "State machine" in modules


def test_write_and_check_documents_detects_drift(tmp_path):
    root = _mini_tree(tmp_path)
    registry = _mini_registry()
    docs = module_docs.render_documents(registry, root)
    assert module_docs.check_documents(docs, root) != []
    module_docs.write_documents(docs, root)
    assert module_docs.check_documents(docs, root) == []

    target = root / "docs/MODULES.md"
    target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    problems = module_docs.check_documents(docs, root)
    assert any("MODULES.md" in problem for problem in problems)


def test_committed_module_registry_and_docs_are_in_sync():
    registry = module_docs.load_registry()
    problems = module_docs.validate_registry(registry, ROOT)
    assert problems == [], "\n".join(problems)
    docs = module_docs.render_documents(registry, ROOT)
    assert module_docs.check_documents(docs, ROOT) == [], (
        "generated module docs drifted; run dev/.venv/bin/python "
        "dev/scripts/gen_module_docs.py"
    )
    modules_doc = (ROOT / "docs/MODULES.md").read_text(encoding="utf-8")
    # The documented modules must carry the four required fields.
    for field in ("**Owner**:", "**Interface**:", "**Invariants**:", "**Dependencies**:"):
        assert field in modules_doc, field
    architecture = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "Layering and import boundaries" in architecture
    assert "anvil.workflow_payload" in architecture  # sanctioned lazy edge rendered
    assert "derived only by services/readiness.py" in architecture
