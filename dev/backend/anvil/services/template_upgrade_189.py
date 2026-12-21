"""Stage lossless v1 template conversions on an offline database copy."""
from __future__ import annotations

import json
import sqlite3

from ..util import ConflictError
from . import templates
from .template_v2 import migrate_legacy_template, validate_template_v2


def _risks(source: dict) -> list[str]:
    """The interactive converter is best-effort. Never infer missing policy here."""
    risks = []
    if set(source) - {"schema_version", "role_slots", "steps",
                      "feedback_rules", "verification"}:
        risks.append("unsupported_definition")
    for key in ("verification", "feedback_rules"):
        if source.get(key):
            risks.append(key)
    if templates._text_slots(source):
        risks.append("role_substitution")
    for slot in source["role_slots"]:
        if not isinstance(slot, dict) or set(slot) - {
                "key", "label", "description", "suggested_roles"}:
            risks.append("slot_metadata")
    for step in source["steps"]:
        if not isinstance(step, dict):
            return ["invalid_step"]
        if step.get("contract"):
            risks.append("contract")
        if "loop" in step:
            risks.append("step_loop")
        if set(step) - templates.STEP_FIELDS:
            risks.append("unsupported_step")
        if step.get("kind") != "decision" and (
                step.get("on_reject") or step.get("max_rework") is not None):
            risks.append("rework_policy")
    return sorted(set(risks))


def prepare_templates(conn: sqlite3.Connection, *, apply: bool) -> list[dict]:
    """Plan or append v2 drafts. Caller controls the offline copy transaction."""
    if apply and not conn.in_transaction:
        raise ValueError("template staging requires an outer transaction")
    rows = conn.execute(
        """SELECT t.id,t.status,t.draft_version,t.published_version,
                  v.state,v.version,v.revision,v.definition_json,v.definition_hash,v.layout_json
             FROM workflow_templates t LEFT JOIN workflow_template_versions v
               ON v.template_id=t.id AND v.version=coalesce(t.draft_version,t.published_version)
            ORDER BY t.id""").fetchall()
    results = []
    for row in rows:
        result = {"template_id": row["id"],
                  "version": row["draft_version"] or row["published_version"],
                  "status": "review", "reasons": []}
        results.append(result)
        if row["status"] == "archived":
            result.update(status="skipped", reasons=["archived"])
            continue
        if row["status"] != "active" or row["state"] != (
                "draft" if row["draft_version"] is not None else "published"):
            result["reasons"] = ["version_conflict"]
            continue
        try:
            source = json.loads(row["definition_json"])
            if not isinstance(source, dict):
                raise ValueError
            if templates._definition_hash(source) != row["definition_hash"]:
                result["reasons"] = ["hash_mismatch"]
                continue
            if source.get("schema_version") == 2:
                result.update(status="skipped", reasons=["already_v2"])
                continue
            if (source.get("schema_version") != 1
                    or not isinstance(source.get("role_slots"), list)
                    or not isinstance(source.get("steps"), list)):
                raise ValueError
            risks = _risks(source)
            if risks:
                result["reasons"] = risks
                continue
            layout = json.loads(row["layout_json"])
            if templates._shape_issues(source, layout):
                result["reasons"] = ["invalid_source"]
                continue
            warnings = []
            definition = migrate_legacy_template(source, warnings=warnings)
            if warnings or validate_template_v2(definition):
                result["reasons"] = ["conversion_warning" if warnings else "invalid_v2"]
                continue
        except (ConflictError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
            result["reasons"] = ["invalid_source"]
            continue
        result["status"] = "ready"
        if apply:
            version = templates.append_migrated_draft(
                conn, row["id"], row, definition, [], created_by="upgrade-1.89")
            result.update(status="staged", draft_version=version)
    return results
