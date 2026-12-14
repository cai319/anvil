"""Utility 调用：通过 CLI 运行时执行，不依赖 ANTHROPIC_* 环境变量。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from anvil import config
from anvil.db import connect
from anvil.services import runtime as runtime_service
from anvil.services import utility


def _prepare_dirs(tmp_path, monkeypatch) -> tuple[Path, Path]:
    user_dir = tmp_path / "runtimes"
    pkg_dir = tmp_path / "builtin"
    user_dir.mkdir()
    pkg_dir.mkdir()
    monkeypatch.setattr(config, "USER_RUNTIMES_DIR", user_dir)
    monkeypatch.setattr(config, "PACKAGE_RUNTIMES_DIR", pkg_dir)
    return user_dir, pkg_dir


def _add_runtime(conn, tmp_path: Path, user_dir: Path, rid: str, body: str) -> None:
    script = tmp_path / f"{rid}.py"
    script.write_text(body, encoding="utf-8")
    definition = {
        "id": rid,
        "display_name": rid,
        "invocation": {
            "args": [str(script), "{{ prompt }}"],
            "cwd": "{{ workspace_path }}",
        },
    }
    (user_dir / f"{rid}.yaml").write_text(
        yaml.safe_dump(definition, allow_unicode=True), encoding="utf-8")
    runtime_service.register(
        conn, id=rid, display_name=rid, executable_path=sys.executable, status="ready")


def _add_argv_runtime(conn, tmp_path: Path, user_dir: Path, rid: str,
                      args: list[str]) -> None:
    """注册一个把渲染后 argv 以 JSON 打印出来的假运行时。"""
    script = tmp_path / f"{rid}.py"
    script.write_text(
        "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    definition = {
        "id": rid,
        "display_name": rid,
        "invocation": {"args": [str(script), *args], "cwd": "{{ workspace_path }}"},
    }
    (user_dir / f"{rid}.yaml").write_text(
        yaml.safe_dump(definition, allow_unicode=True), encoding="utf-8")
    runtime_service.register(
        conn, id=rid, display_name=rid, executable_path=sys.executable, status="ready")


def _render_argv(conn, *args, **kwargs) -> list[str]:
    import json
    return json.loads(utility.generate(conn, "hello", *args, **kwargs))


def test_generate_renders_effort_instead_of_literal(tmp_path, monkeypatch):
    """真实 claude-code 模板带 ``{{ effort }}``；utility 必须渲染为 low。"""
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_argv_runtime(conn, tmp_path, user_dir, "argv",
                      ["--print", "--effort", "{{ effort }}", "--", "{{ prompt }}"])

    argv = _render_argv(conn, runtime_id="argv")

    assert "{{ effort }}" not in argv
    assert argv[argv.index("--effort") + 1] == config.UTILITY_EFFORT
    assert argv[-1] == "hello"


def test_generate_accepts_explicit_effort_and_model(tmp_path, monkeypatch):
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_argv_runtime(conn, tmp_path, user_dir, "argv",
                      ["--print", "--effort", "{{ effort }}", "--", "{{ prompt }}"])

    argv = _render_argv(conn, runtime_id="argv", effort="medium", model="cli-model")

    sep = argv.index("--")
    assert argv[sep - 4:sep] == ["--effort", "medium", "--model", "cli-model"]
    assert argv[-1] == "hello"


def test_generate_omits_model_when_empty(tmp_path, monkeypatch):
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_argv_runtime(conn, tmp_path, user_dir, "argv",
                      ["--print", "--effort", "{{ effort }}", "--", "{{ prompt }}"])

    argv = _render_argv(conn, runtime_id="argv")

    assert "--model" not in argv


def test_generate_passes_max_budget_when_positive(tmp_path, monkeypatch):
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_argv_runtime(conn, tmp_path, user_dir, "argv",
                      ["--print", "--effort", "{{ effort }}", "--", "{{ prompt }}"])

    argv = _render_argv(conn, runtime_id="argv", max_budget_usd=2.5)

    idx = argv.index("--max-budget-usd")
    assert argv[idx + 1] == "2.5"
    assert argv.index("--") > idx + 1


def test_generate_uses_ready_runtime_as_fallback(tmp_path, monkeypatch):
    """没有显式默认时，退到第一个 ready 运行时。"""
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_runtime(conn, tmp_path, user_dir, "fake-utility",
                 "import sys\nprint(sys.argv[1] if len(sys.argv) > 1 else '')\n")

    assert utility.generate(conn, "hello world") == "hello world"


@pytest.mark.parametrize(
    "runtime_id, expected",
    [(None, "B"), ("runtime-a", "A")],
    ids=["default", "explicit-override"],
)
def test_default_and_explicit_runtime_selection(tmp_path, monkeypatch,
                                                runtime_id, expected):
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_runtime(conn, tmp_path, user_dir, "runtime-a", "print('A')\n")
    _add_runtime(conn, tmp_path, user_dir, "runtime-b", "print('B')\n")

    utility.set_default_runtime_id(conn, "runtime-b")
    assert utility.get_default_runtime_id(conn) == "runtime-b"
    assert utility.generate(conn, "x", runtime_id=runtime_id) == expected


def test_no_runtime_raises_actionable_error(tmp_path, monkeypatch):
    _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))

    with pytest.raises(utility.UtilityError) as exc:
        utility.generate(conn, "x", timeout=1)
    assert "没有可用的运行时" in str(exc.value)


def test_timeout_is_reported(tmp_path, monkeypatch):
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_runtime(conn, tmp_path, user_dir, "slow", "import time\ntime.sleep(5)\n")

    with pytest.raises(utility.UtilityError) as exc:
        utility.generate(conn, "x", runtime_id="slow", timeout=0.2)
    assert "超时" in str(exc.value)


def test_nonzero_exit_includes_output(tmp_path, monkeypatch):
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_runtime(conn, tmp_path, user_dir, "failing",
                 "import sys\nprint('boom', file=sys.stderr)\nsys.exit(3)\n")

    with pytest.raises(utility.UtilityError) as exc:
        utility.generate(conn, "x", runtime_id="failing", timeout=5)
    msg = str(exc.value)
    assert "退出码 3" in msg
    assert "boom" in msg


def test_empty_output_is_reported(tmp_path, monkeypatch):
    user_dir, _ = _prepare_dirs(tmp_path, monkeypatch)
    conn = connect(str(tmp_path / "test.db"))
    _add_runtime(conn, tmp_path, user_dir, "empty", "pass\n")

    with pytest.raises(utility.UtilityError) as exc:
        utility.generate(conn, "x", runtime_id="empty", timeout=5)
    assert "没有返回内容" in str(exc.value)
