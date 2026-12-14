"""Hidden replay suite storage (v1.50 P2).

Files are the source of truth: suite index + per-item JSON. The index stores
only paths/hashes/counts; prompt/verifier bodies stay in item files and are
never written to SQLite or the diagnosis.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .. import config
from ..util import now_iso

SCHEMA_VERSION = 1
MIN_HELD_IN = 8
MIN_HELD_OUT = 8
#: The 8+8 starter set is a startup smoke gate only. Promotion evidence needs
#: an explicitly labelled promotion suite (ticket #335).
GATE_SMOKE = "smoke"
GATE_PROMOTION = "promotion"
GATES = (GATE_SMOKE, GATE_PROMOTION)
#: Real-task family semantics a promotion suite must cover. A negative-transfer
#: family is a task where retrieved knowledge must NOT fire.
REQUIRED_PROMOTION_FAMILIES = (
    "success", "failure", "rework", "handoff", "negative_transfer")
NEGATIVE_TRANSFER_FAMILY = "negative_transfer"
#: The primary metric measures business value, not knowledge-card activity.
PRIMARY_METRICS = ("first_pass_acceptance", "human_rework")
_SUITE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class SuiteNotFound(ValueError):
    """The requested suite does not exist on disk."""


class SuiteNotQualified(ValueError):
    """The suite exists but does not qualify for the promotion gate."""


def _canonical(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def suite_root(suite_id: str) -> Path:
    suite_id = str(suite_id or "").strip()
    if not _SUITE_RE.match(suite_id):
        raise ValueError(f"invalid suite id: {suite_id!r}")
    return config.ROLE_EVAL_DIR / "suites" / suite_id


def suite_path(suite_id: str) -> Path:
    return suite_root(suite_id) / "suite.json"


def items_dir(suite_id: str) -> Path:
    return suite_root(suite_id) / "items"


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(path)


def _load_index(suite_id: str) -> dict:
    path = suite_path(suite_id)
    if not path.is_file():
        raise SuiteNotFound(f"suite not found: {suite_id}")
    return _read_json(path)


def _gate(index: dict) -> str:
    """Gate for a suite; legacy indexes predate the field and are smoke."""
    gate = str(index.get("gate") or GATE_SMOKE)
    return gate if gate in GATES else GATE_SMOKE


def create_suite(suite_id: str, *, name: str = "", description: str = "",
                 hidden: bool = True, gate: str = GATE_SMOKE,
                 primary_metric: str | None = None,
                 guardrails: dict | list | None = None) -> dict:
    root = suite_root(suite_id)
    if suite_path(suite_id).exists():
        raise ValueError(f"suite already exists: {suite_id}")
    gate = str(gate or GATE_SMOKE)
    if gate not in GATES:
        raise ValueError(f"gate must be one of {GATES}: {gate!r}")
    if gate == GATE_PROMOTION:
        if primary_metric not in PRIMARY_METRICS:
            raise ValueError(
                f"promotion suite requires primary_metric in {PRIMARY_METRICS}")
        if not guardrails:
            raise ValueError("promotion suite requires recorded guardrails")
    root.mkdir(parents=True, exist_ok=True)
    items_dir(suite_id).mkdir(parents=True, exist_ok=True)
    now = now_iso()
    index = {
        "schema_version": SCHEMA_VERSION,
        "suite_id": suite_id,
        "name": name or suite_id,
        "description": description,
        "hidden": bool(hidden),
        "gate": gate,
        "primary_metric": primary_metric,
        "guardrails": guardrails,
        "status": "draft",
        "version": 1,
        "created_at": now,
        "updated_at": now,
        "frozen_at": None,
        "digest": None,
        "items": [],
    }
    _write_json(suite_path(suite_id), index)
    return index


def _validate_item(item: dict) -> dict:
    if not isinstance(item, dict):
        raise ValueError("item must be an object")
    split = str(item.get("split") or "")
    if split not in ("held_in", "held_out"):
        raise ValueError("item.split must be held_in|held_out")
    family = str(item.get("family") or "").strip()
    if not family:
        raise ValueError("item.family is required")
    item_id = str(item.get("item_id") or "").strip()
    if not item_id:
        raise ValueError("item.item_id is required")
    prompt = item.get("prompt")
    if not isinstance(prompt, dict):
        raise ValueError("item.prompt must be an object")
    verifier = item.get("verifier")
    if not isinstance(verifier, dict) or not isinstance(verifier.get("checks"), list):
        raise ValueError("item.verifier.checks must be a list")
    return item


def _validate_promotion_item(item: dict) -> None:
    """Promotion items carry the real-task family semantics (ticket #335)."""
    family = item["family"]
    if family not in REQUIRED_PROMOTION_FAMILIES:
        raise ValueError(
            f"promotion item.family must be one of {REQUIRED_PROMOTION_FAMILIES}")
    if not isinstance(item.get("knowledge_should_fire"), bool):
        raise ValueError(
            "promotion item requires boolean knowledge_should_fire "
            "(negative_transfer must be false)")
    expected = family != NEGATIVE_TRANSFER_FAMILY
    if item["knowledge_should_fire"] != expected:
        raise ValueError(
            "knowledge_should_fire must be "
            f"{expected} for family {family!r}")


def add_item(suite_id: str, item: dict) -> str:
    index = _load_index(suite_id)
    item = _validate_item(dict(item))
    if _gate(index) == GATE_PROMOTION:
        _validate_promotion_item(item)
    item["suite_id"] = suite_id
    if any(x["item_id"] == item["item_id"] for x in index["items"]):
        raise ValueError(f"duplicate item_id: {item['item_id']}")
    opposite = "held_out" if item["split"] == "held_in" else "held_in"
    for existing in index["items"]:
        if existing["split"] == opposite and existing["family"] == item["family"]:
            raise ValueError(
                f"family leak: {item['family']} appears in both splits")
    name = _sha_text(item["item_id"])[:20] + ".json"
    path = items_dir(suite_id) / name
    _write_json(path, item)
    index["items"].append({
        "item_id": item["item_id"],
        "split": item["split"],
        "family": item["family"],
        "path": str(path.relative_to(suite_root(suite_id))),
        "sha256": _sha_file(path),
    })
    index["updated_at"] = now_iso()
    index["digest"] = None
    index["status"] = "draft"
    _write_json(suite_path(suite_id), index)
    return item["item_id"]


def _counts(index: dict) -> dict:
    counts = {"held_in": 0, "held_out": 0}
    for item in index.get("items", []):
        counts[item["split"]] = counts.get(item["split"], 0) + 1
    return counts


def _families(index: dict, split: str) -> set[str]:
    return {x["family"] for x in index.get("items", []) if x["split"] == split}


def families_disjoint(index: dict) -> bool:
    return _families(index, "held_in").isdisjoint(_families(index, "held_out"))


def ready(index: dict) -> bool:
    counts = _counts(index)
    return (counts["held_in"] >= MIN_HELD_IN
            and counts["held_out"] >= MIN_HELD_OUT
            and families_disjoint(index))


def _families_all(index: dict) -> set[str]:
    return _families(index, "held_in") | _families(index, "held_out")


def _promotion_problems(index: dict, *, require_frozen: bool = True) -> list[str]:
    problems: list[str] = []
    if _gate(index) != GATE_PROMOTION:
        problems.append("gate is smoke, not promotion")
    counts = _counts(index)
    if (counts["held_in"] < MIN_HELD_IN
            or counts["held_out"] < MIN_HELD_OUT):
        problems.append(
            f"insufficient items (need {MIN_HELD_IN}+{MIN_HELD_OUT})")
    if not families_disjoint(index):
        problems.append("family leak across splits")
    missing = sorted(set(REQUIRED_PROMOTION_FAMILIES) - _families_all(index))
    if missing:
        problems.append("missing required families: " + ", ".join(missing))
    if index.get("primary_metric") not in PRIMARY_METRICS:
        problems.append(
            f"primary_metric must be one of {PRIMARY_METRICS}")
    if not index.get("guardrails"):
        problems.append("guardrails must be recorded")
    if require_frozen and (index.get("status") != "frozen"
                           or not index.get("digest")):
        problems.append("suite is not frozen")
    return problems


def _gate_report(index: dict) -> dict:
    problems = _promotion_problems(index)
    return {
        "suite_id": index.get("suite_id"),
        "gate": _gate(index),
        "qualified": not problems,
        "shadow_only": bool(problems),
        "reason": "; ".join(problems) if problems else "qualified",
        "primary_metric": index.get("primary_metric"),
        "guardrails": index.get("guardrails") or {},
        "required_families": list(REQUIRED_PROMOTION_FAMILIES),
        "missing_families": sorted(
            set(REQUIRED_PROMOTION_FAMILIES) - _families_all(index)),
        "counts": _counts(index),
    }


def promotion_gate(suite_id: str) -> dict:
    """Gate report for ``suite_id``; a missing suite is shadow-only."""
    try:
        index = _load_index(suite_id)
    except SuiteNotFound:
        return {
            "suite_id": suite_id,
            "gate": None,
            "qualified": False,
            "shadow_only": True,
            "reason": "suite_not_found",
            "primary_metric": None,
            "guardrails": {},
            "required_families": list(REQUIRED_PROMOTION_FAMILIES),
            "missing_families": list(REQUIRED_PROMOTION_FAMILIES),
            "counts": {"held_in": 0, "held_out": 0},
        }
    return _gate_report(index)


def _digest(index: dict) -> str:
    body = {
        "suite_id": index["suite_id"],
        "schema_version": index["schema_version"],
        "gate": _gate(index),
        "primary_metric": index.get("primary_metric"),
        "guardrails": index.get("guardrails"),
        "items": sorted(
            (x["item_id"], x["split"], x["family"], x["sha256"])
            for x in index["items"]),
    }
    return "sha256:" + _sha_text(_canonical(body))


def freeze(suite_id: str) -> str:
    index = _load_index(suite_id)
    if _gate(index) == GATE_PROMOTION:
        problems = _promotion_problems(index, require_frozen=False)
        if problems:
            raise SuiteNotQualified("; ".join(problems))
    index["digest"] = _digest(index)
    index["status"] = "frozen"
    index["frozen_at"] = now_iso()
    index["updated_at"] = index["frozen_at"]
    _write_json(suite_path(suite_id), index)
    return index["digest"]


def load_suite(suite_id: str) -> dict:
    index = _load_index(suite_id)
    root = suite_root(suite_id)
    items: list[dict] = []
    item_digests: dict[str, str] = {}
    for entry in index["items"]:
        path = root / entry["path"]
        if not path.is_file():
            raise ValueError(f"missing item file: {entry['item_id']}")
        if _sha_file(path) != entry["sha256"]:
            raise ValueError(f"item hash mismatch: {entry['item_id']}")
        item = _read_json(path)
        if item.get("item_id") != entry["item_id"]:
            raise ValueError(f"item id mismatch: {entry['item_id']}")
        items.append(item)
        # The index hash identifies the exact item file. Expose it so the
        # evaluator can key cached baseline replays without reading bodies.
        item_digests[entry["item_id"]] = entry["sha256"]
    digest = index.get("digest") or _digest(index)
    promotion = _gate_report(index)
    return {
        "suite_id": suite_id,
        "name": index["name"],
        "schema_version": index["schema_version"],
        "status": index["status"],
        "version": index["version"],
        "hidden": index.get("hidden", True),
        "digest": digest,
        "counts": _counts(index),
        "ready": ready(index),
        "families_disjoint": families_disjoint(index),
        "gate": promotion["gate"],
        "qualified": promotion["qualified"],
        "shadow_only": promotion["shadow_only"],
        "promotion": promotion,
        "primary_metric": promotion["primary_metric"],
        "guardrails": promotion["guardrails"],
        "required_families": promotion["required_families"],
        "families": sorted(_families_all(index)),
        "items": items,
        "item_digests": item_digests,
    }


def status(suite_id: str) -> dict:
    index = _load_index(suite_id)
    promotion = _gate_report(index)
    return {
        "suite_id": suite_id,
        "status": index["status"],
        "version": index["version"],
        "hidden": index.get("hidden", True),
        "digest": index.get("digest"),
        "counts": _counts(index),
        "minimum": {"held_in": MIN_HELD_IN, "held_out": MIN_HELD_OUT},
        "ready": ready(index),
        "families_disjoint": families_disjoint(index),
        "gate": promotion["gate"],
        "qualified": promotion["qualified"],
        "shadow_only": promotion["shadow_only"],
        "primary_metric": promotion["primary_metric"],
        "guardrails": promotion["guardrails"],
        "required_families": promotion["required_families"],
        "missing_families": promotion["missing_families"],
        "families": sorted(_families_all(index)),
    }


def list_suites() -> list[dict]:
    root = config.ROLE_EVAL_DIR / "suites"
    if not root.is_dir():
        return []
    return [status(p.name) for p in sorted(root.iterdir()) if p.is_dir()]
