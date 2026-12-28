"""Stage lossless v1 template conversions on an offline database copy."""
from __future__ import annotations

from collections import Counter
from itertools import groupby
import json
import sqlite3

from ..util import ConflictError
from . import evidence_contract, templates
from .template_v2 import concrete_to_template_v2, migrate_legacy_template, validate_template_v2


_INVALID = (ConflictError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError)


def _risks(source: dict) -> Counter:
    """Count policies requiring review without emitting their names or contents."""
    risks = Counter()

    def count(node, keys, prefix=""):
        for key in keys:
            value = node.get(key)
            if value:
                risks[prefix + key] += len(value) if isinstance(value, list) else 1

    def policies(node, *, loop_step=False):
        if not isinstance(node, dict):
            return
        if node.get("contract"):
            risks["contract"] += 1
        risks.update(evidence_contract.canonical_contract_fields(node).keys())
        count(node, ("verification", "feedback_rules"))
        if loop_step:
            count(node, ("entry", "acceptance"), "loop_step_")
        loop = node.get("loop")
        if isinstance(loop, dict):
            count(loop, ("entry", "acceptance", "body"), "loop_")
            policies(loop)
            for phase in templates.LOOP_PHASES:
                policies(loop.get(phase), loop_step=True)
            for logical in loop.get("body") or []:
                policies(logical, loop_step=True)

    policies(source)
    if set(source) - {"schema_version", "role_slots", "steps",
                      "feedback_rules", "verification"}:
        risks["unsupported_definition"] += 1
    if templates._text_slots(source):
        risks["role_substitution"] += 1
    for slot in source["role_slots"]:
        if not isinstance(slot, dict) or set(slot) - {
                "key", "label", "description", "suggested_roles"}:
            risks["slot_metadata"] += 1
    for step in source["steps"]:
        if not isinstance(step, dict):
            risks["invalid_step"] += 1
            continue
        policies(step)
        if set(step) - templates.STEP_FIELDS:
            risks["unsupported_step"] += 1
        if step.get("kind") != "decision" and (
                step.get("on_reject") or step.get("max_rework") is not None):
            risks["rework_policy"] += 1
        if "loop" in step:
            risks["step_loop"] += 1

    return risks


def _inspect(row, state: str) -> tuple[dict | None, list[str], dict]:
    if row is None or row["state"] != state:
        return None, ["version_conflict"], {}
    try:
        source = json.loads(row["definition_json"])
        if not isinstance(source, dict) or type(source.get("schema_version")) is not int:
            raise ValueError
        if templates._definition_hash(source) != row["definition_hash"]:
            return None, ["hash_mismatch"], {}
        if source.get("schema_version") == 2:
            if any(i["severity"] == "error" for i in validate_template_v2(source)):
                return None, ["invalid_v2"], {}
            return source, [], {}
        if (source.get("schema_version") != 1
                or not isinstance(source.get("role_slots"), list)
                or not isinstance(source.get("steps"), list)):
            raise ValueError
        risks = _risks(source)
        if not risks and templates._shape_issues(source, json.loads(row["layout_json"])):
            raise ValueError
        return source, sorted(risks), dict(risks)
    except _INVALID:
        return None, ["invalid_source"], {}


def _publication_risk(row) -> str | None:
    source, _, _ = _inspect(row, "published")
    if source is None:
        return "unresolved"
    return "v1" if source["schema_version"] == 1 else None


def _preview(source: dict) -> dict[str, int]:
    """Compare a concrete round trip in memory. Never infer or grant roles."""
    try:
        mapping = {}
        for slot in source["role_slots"]:
            roles = {slot[k] for k in ("role", "bound_role", "default_role") if slot.get(k)}
            if len(roles) != 1 or slot["key"] in mapping:
                return {"role_mapping_unresolved": 1}
            role = roles.pop()
            if not isinstance(role, str) or not role.strip():
                return {"role_mapping_unresolved": 1}
            mapping[slot["key"]] = role
        before = templates.compile_definition(source, mapping)
        candidate = concrete_to_template_v2(before)
        after = templates.compile_definition(candidate, {})
        counts = Counter(recompiled=1)

        def comparable(node):
            # The v1 compiler can leave reviewer slots on logical steps.
            reviewers = {node[k] for k in ("reviewer", "verifier", "reviewer_role", "verifier_role")
                         if node.get(k)}
            reviewers.update(mapping.get(node[k]) for k in ("reviewer_slot", "verifier_slot")
                             if node.get(k))
            return {**node, **evidence_contract.canonical_contract_fields(node),
                    "role": node.get("role") or node.get("role_slug"), "reviewer": reviewers}

        def compare(old, new, prefix=""):
            old, new = comparable(old), comparable(new)
            for field in ("id", "role", "reviewer", "depends_on", "on_reject", "max_rework",
                          "gate", "cycles", "concurrency", "loop_key", "entry", "acceptance",
                          "contract", "evidence_contract", "verification_contract",
                          "feedback_rules", "verification"):
                value = old.get(field)
                if value != new.get(field):
                    if value is None and new.get(field) == []:
                        continue
                    label = field if field == "loop_key" else prefix + field
                    counts["changed_" + label] += (
                        max(1, len(value)) if isinstance(value, list) else 1)
            for field in ("steps", "body"):
                left, right = old.get(field) or [], new.get(field) or []
                if len(left) != len(right):
                    counts["changed_" + field] += 1
                for x, y in zip(left, right):
                    compare(x, y)
            if old.get("loop") or new.get("loop"):
                compare(old.get("loop") or {}, new.get("loop") or {}, "loop_")

        compare(before, after)
        # The legacy top-level loop becomes an appended step. Its phase names
        # become logical step IDs, outside the positional comparison above.
        if before.get("loop"):
            body = {step["id"]: step for step in after["steps"][-1]["loop"]["body"]}
            for phase in templates.LOOP_PHASES:
                spec = before["loop"].get(phase)
                if isinstance(spec, dict):
                    compare({"id": phase, **spec}, body.get(phase, {}))
        return dict(counts)
    except _INVALID:
        return {"cannot_recompile": 1}


def prepare_templates(conn: sqlite3.Connection, *, apply: bool) -> list[dict]:
    """Stage the draft-first source, checking the live publication independently."""
    if apply and not conn.in_transaction:
        raise ValueError("template staging requires an outer transaction")
    rows = conn.execute(
        """SELECT t.id,t.status,t.draft_version,t.published_version,
                  v.state,v.version,v.revision,v.definition_json,v.definition_hash,v.layout_json
             FROM workflow_templates t LEFT JOIN workflow_template_versions v
               ON v.template_id=t.id AND (v.state='published'
                    OR v.version IN (t.draft_version,t.published_version))
            ORDER BY t.id""")
    results, pending = [], []
    for tid, group in groupby(rows, key=lambda row: row["id"]):
        versions = {row["version"]: row for row in group}
        template = next(iter(versions.values()))
        draft, published = template["draft_version"], template["published_version"]
        version = draft if draft is not None else published
        result = {"template_id": tid, "version": version, "status": "review", "reasons": [],
                  "published_review": False, "published_reasons": []}
        results.append(result)
        # Explicit version selection also resolves previous publications.
        history = Counter()
        for number, past in versions.items():
            if number != published and past["state"] == "published":
                risk = _publication_risk(past)
                if risk:
                    history["historical_" + risk] += 1
        if history:
            result["historical_risks"] = dict(history)
        # Archiving hides a template from lists but does not disable direct application.
        if published is not None:
            source, reasons, counts = _inspect(versions.get(published), "published")
            live = ["published_v1", *reasons] if source and source["schema_version"] == 1 else reasons
            result.update(published_review=bool(live), published_reasons=live)
            if counts:
                result["published_counts"] = counts
        if template["status"] == "archived":
            result.update(status="skipped", reasons=["archived"])
            continue
        if template["status"] != "active" or version is None:
            result["reasons"] = ["version_conflict"]
            continue
        row = versions.get(version)
        if draft is not None:
            source, reasons, counts = _inspect(row, "draft")
            if counts:
                result["draft_counts"] = counts
        if reasons:
            if source is not None:
                result["preview"] = _preview(source)
            result["reasons"] = reasons
            continue
        if source["schema_version"] == 2:
            result.update(status="skipped", reasons=["already_v2"])
            continue
        try:
            warnings = []
            definition = migrate_legacy_template(source, warnings=warnings)
            if warnings or validate_template_v2(definition):
                result["reasons"] = ["conversion_warning" if warnings else "invalid_v2"]
                continue
        except _INVALID:
            result["reasons"] = ["invalid_source"]
            continue
        result["status"] = "ready"
        if apply:
            pending.append((result, row, definition))
    # Finish the scan before changing draft pointers in the same tables.
    for result, row, definition in pending:
        version = templates.append_migrated_draft(
            conn, result["template_id"], row, definition, [], created_by="upgrade-1.89")
        result.update(status="staged", draft_version=version)
    return results


def inspect_template_pins(conn: sqlite3.Connection) -> dict[str, int]:
    """Check historical publications referenced by live consumers, once per version.

    Task seeds may follow the current publication. Workflow rows record the
    version used at creation, so a missing workflow version cannot be inferred.
    """
    rows = conn.execute("""
        WITH seeds AS (
            SELECT CASE WHEN json_valid(plan_seed_json) THEN plan_seed_json END AS seed
              FROM tasks
             WHERE status NOT IN ('done','closed') AND plan_seed_json IS NOT NULL
        ), drafts AS (
            SELECT CASE WHEN json_valid(tree_json) THEN tree_json END AS tree
              FROM board_drafts WHERE kind='workflow' AND status='pending'
        ), draft_refs AS (
            SELECT tree IS NULL AS damaged,
                   COALESCE(NULLIF(json_extract(tree,'$.template.id'),''),
                            json_extract(tree,'$.template_seed.template_id')) AS tid,
                   COALESCE(NULLIF(json_extract(tree,'$.template.version'),0),
                            json_extract(tree,'$.template_seed.version')) AS version
              FROM drafts
        ), refs(kind,tid,version) AS (
            SELECT 'task', json_extract(seed,'$.template_id'), json_extract(seed,'$.version')
              FROM seeds
             WHERE seed IS NULL OR json_extract(seed,'$.template_id') IS NOT NULL
            UNION ALL
            SELECT 'workflow', template_id, template_version FROM workflows
             WHERE status NOT IN ('done','closed','terminated')
               AND (template_id IS NOT NULL OR template_version IS NOT NULL)
            UNION ALL
            SELECT 'draft', tid, version FROM draft_refs
             WHERE damaged OR tid IS NOT NULL OR version IS NOT NULL
        ), pins AS (
            SELECT t.id, CASE WHEN r.kind='task' THEN COALESCE(r.version,t.published_version)
                             ELSE r.version END AS target,
                   SUM(r.kind='task') AS task, SUM(r.kind='workflow') AS workflow,
                   SUM(r.kind='draft') AS draft
              FROM refs r LEFT JOIN workflow_templates t ON t.id=r.tid
             GROUP BY t.id,target
        )
        SELECT p.task,p.workflow,p.draft,v.state,v.definition_json,v.definition_hash,v.layout_json
          FROM pins p
          LEFT JOIN workflow_template_versions v
            ON v.template_id=p.id AND v.version=p.target
    """)
    counts = Counter()
    for row in rows:
        risk = _publication_risk(row)
        if risk:
            for kind in ("task", "workflow", "draft"):
                if row[kind]:
                    counts[kind + "_" + risk] += row[kind]
    return dict(counts)
