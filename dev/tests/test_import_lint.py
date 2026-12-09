"""P2-3: import dependency lint enforces module layers and import style."""
from __future__ import annotations

import sys
from pathlib import Path

from scripts import import_lint


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _rules(violations) -> set[str]:
    return {v.rule for v in violations}


def test_repository_passes_import_lint():
    assert import_lint.collect_violations() == []


def test_eager_upward_import_is_reported(tmp_path):
    _write(tmp_path, "anvil/services/bad.py", "from ..graph import nodes\n")
    _write(tmp_path, "anvil/graph/nodes.py", "")

    violations = import_lint.collect_violations(tmp_path)

    assert [v.rule for v in violations] == ["layer-violation"]
    assert violations[0].lazy is False
    assert violations[0].target == "anvil.graph.nodes"


def test_lazy_upward_import_is_reported(tmp_path):
    _write(
        tmp_path,
        "anvil/services/bad.py",
        "def f():\n    from ..graph import nodes\n    return nodes\n",
    )
    _write(tmp_path, "anvil/graph/nodes.py", "")

    violations = import_lint.collect_violations(tmp_path)

    assert [v.rule for v in violations] == ["lazy-layer-violation"]
    assert violations[0].lazy is True


def test_downward_and_core_lazy_imports_are_allowed(tmp_path):
    _write(
        tmp_path,
        "anvil/graph/nodes.py",
        "def f():\n    from ..services import runs\n    return runs\n",
    )
    _write(tmp_path, "anvil/services/runs.py", "")
    _write(
        tmp_path,
        "anvil/services/render_user.py",
        "def f():\n    from ..graph.render import render_template\n"
        "    return render_template\n",
    )
    _write(tmp_path, "anvil/graph/render.py", "")

    assert import_lint.collect_violations(tmp_path) == []


def test_star_import_is_reported(tmp_path):
    _write(tmp_path, "anvil/services/bad.py", "from ..util import *\n")
    _write(tmp_path, "anvil/util.py", "")

    violations = import_lint.collect_violations(tmp_path)

    assert _rules(violations) == {"star-import"}


def test_bulk_package_init_is_reported(tmp_path):
    modules = "\n".join(f"    m{i}," for i in range(import_lint.MAX_INIT_SUBMODULES + 1))
    _write(
        tmp_path,
        "anvil/services/__init__.py",
        "from . import (\n" + modules + "\n)\n",
    )
    for i in range(import_lint.MAX_INIT_SUBMODULES + 1):
        _write(tmp_path, f"anvil/services/m{i}.py", "")

    violations = import_lint.collect_violations(tmp_path)

    assert [v.rule for v in violations] == ["package-init-bulk-import"]


def test_allowlisted_legacy_lazy_import_is_not_reported(tmp_path):
    _write(
        tmp_path,
        "anvil/services/context_assembler.py",
        "def f():\n    from ..graph import nodes\n    return nodes\n",
    )
    _write(tmp_path, "anvil/graph/nodes.py", "")

    assert import_lint.collect_violations(tmp_path) == []


def test_cli_exit_code_reflects_violations(tmp_path, capsys):
    _write(tmp_path, "anvil/services/bad.py", "from ..graph import nodes\n")
    _write(tmp_path, "anvil/graph/nodes.py", "")

    assert import_lint.main(["--root", str(tmp_path)]) == 1
    assert "layer-violation" in capsys.readouterr().out

    clean = tmp_path / "clean"
    _write(clean, "anvil/services/ok.py", "from .. import config\n")
    assert import_lint.main(["--root", str(clean)]) == 0


def test_script_runs_as_module():
    # The documented command is `python -m scripts.import_lint` from dev/.
    import subprocess

    dev = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.import_lint"],
        cwd=dev,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
