"""v1.88.0 #482: canonical Context Packet does not import legacy context paths."""
from __future__ import annotations

import ast
from pathlib import Path


def _imported_modules(path: str | Path) -> set[str]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = "." * node.level + module
            names.add(module)
            for alias in node.names:
                names.add(f"{module}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
    return names


def test_context_packet_and_blocks_do_not_depend_on_legacy_context_modules():
    from anvil.services import context_blocks, context_delivery, context_packet
    from anvil.services import delivery_queue

    for module in (context_packet, context_blocks, context_delivery,
                   delivery_queue):
        imports = _imported_modules(module.__file__)
        assert not any(
            name.endswith("context_engine") or name.endswith("context_assembler")
            for name in imports), (module.__name__, imports)


def test_context_packet_uses_extracted_block_builder(monkeypatch):
    from anvil.services import context_blocks, context_packet

    called: dict = {}

    def fake_build(conn_, role, task_id, **kwargs):
        called.update({"role": role, "task_id": task_id, **kwargs})
        return [{
            "priority": 10, "order": 10, "cap": 500, "min": 10,
            "text": "## 抽取块\nEXTRACTED_BLOCK_MARKER",
            "name": "extracted", "kind": "knowledge",
        }]

    monkeypatch.setattr(context_blocks, "build_context_blocks", fake_build)
    conn = __import__("anvil.db", fromlist=["connect"]).connect(":memory:")
    try:
        conn.execute(
            "INSERT INTO tasks (id,title,status,created_at,updated_at) "
            "VALUES ('T1','t','in_progress','2026-01-01T00:00:00+00:00',"
            "'2026-01-01T00:00:00+00:00')")
        conn.commit()
        blocks = context_packet._optional_blocks(conn, "dev", "T1", None)
        assert any("EXTRACTED_BLOCK_MARKER" in str(getattr(b, "text", ""))
                   for b in blocks)
        assert called.get("task_id") == "T1"
        assert called.get("role") == "dev"
    finally:
        conn.close()
