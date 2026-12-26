"""The CLI, backend and frontend must ship the same build as dev/VERSION."""

import json
import tomllib
from pathlib import Path

from anvil.version import VERSION
from anvil_cli import __version__


def test_distribution_versions_match_build():
    dev = Path(__file__).resolve().parents[1]
    version = (dev / "VERSION").read_text(encoding="utf-8").strip()
    assert version == VERSION == __version__
    for package in ("backend", "agentcli"):
        metadata = tomllib.loads((dev / package / "pyproject.toml").read_text(encoding="utf-8"))
        assert metadata["project"]["version"] == version, package

    frontend = dev / "frontend"
    package_json = json.loads((frontend / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((frontend / "package-lock.json").read_text(encoding="utf-8"))
    assert package_json["version"] == lock["version"] == lock["packages"][""]["version"] == version
