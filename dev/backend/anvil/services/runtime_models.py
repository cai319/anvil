"""Local model suggestions only. Never start a CLI or request a generation."""
import json
import os
import re
from pathlib import Path

MODEL_RUNTIMES = {"claude-code", "codex-cli", "gemini-cli"}


def valid_model_id(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9./:_+@\[\]-]{0,127}", value))


def _read(path: Path) -> dict:
    try:
        if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            return {}
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _items(value: object) -> list:
    return value if isinstance(value, list) else []


def model_choices(rid: str, capabilities: dict) -> list[str]:
    if rid not in MODEL_RUNTIMES:
        return []
    choices = list(_items(capabilities.get("models")))
    home = Path.home()
    if rid == "codex-cli":
        root = Path(os.getenv("CODEX_HOME") or home / ".codex")
        cache = _read(root / "models_cache.json")
        choices.extend(m.get("slug") for m in _items(cache.get("models"))
                       if isinstance(m, dict) and m.get("visibility", "list") == "list")
    elif rid == "claude-code":
        root = Path(os.getenv("CLAUDE_CONFIG_DIR") or home / ".claude")
        config = _read(root / "settings.json")
        allowed = config.get("availableModels")
        if isinstance(allowed, list):
            choices = allowed
        else:
            choices.extend([config.get("model"), "sonnet", "opus", "haiku"])
    elif rid == "gemini-cli":
        model = _read(home / ".gemini" / "settings.json").get("model")
        choices.append(model.get("name") if isinstance(model, dict) else model)
    return list(dict.fromkeys(m for m in choices if valid_model_id(m)))
