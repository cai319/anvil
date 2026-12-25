"""Runtime Slice Evidence/Verification Contract projection (#500/#502).

Extracted from the large planning/validation module ``evidence_contract``:
resolves the effective runtime contract from persisted Slice projections or
the approved definition, derives legacy topology compatibility contracts for
historical workflows, and binds contract refs into engine Acceptance Evidence.
"""
from __future__ import annotations

import copy
import json
import sqlite3
from typing import Any

from . import evidence_contract as _ec

CONTRACT_VERSION = _ec.CONTRACT_VERSION
EVIDENCE_KINDS = _ec.EVIDENCE_KINDS
CANDIDATE_KINDS = _ec.CANDIDATE_KINDS


_LOOP_VERIFY_WORDS = ("verify", "verification", "repair", "fix", "验证", "修复", "复验")
_FLAT_VERIFY_WORDS = ("verify", "verification", "验证", "复验", "review")


def _raw_slice_projection(row: dict | None) -> dict | None:
    if not isinstance(row, dict):
        return None
    raw = row.get("slice_evidence_contract")
    if isinstance(raw, dict):
        return raw
    raw_json = row.get("slice_evidence_contract_json")
    if raw_json:
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            return parsed
    return None




def row_looks_like_verifier(row: dict | None) -> bool:
    """Whether a workflow_slices row is a verify/verifier Slice.

    Structured contracts take precedence (verification_contract => verify,
    evidence_contract requirements => producer). Legacy rows fall back to the
    historical verifier_role / naming heuristic.
    """
    if not isinstance(row, dict):
        return False
    kind = str(row.get("kind") or "task")
    slice_kind = str(row.get("slice_kind") or "flat")
    if kind in ("decision", "plan_slices", "split_plan") or slice_kind in (
            "decision_gate", "split_plan", "loop_header"):
        return False
    projection = _raw_slice_projection(row)
    if isinstance(projection, dict):
        if isinstance(projection.get("verification_contract"), dict):
            return True
        if projection.get("requirements"):
            return False
    logical = str(row.get("logical_step_id") or "").lower()
    title = str(row.get("title") or "").lower()
    slice_id = str(row.get("slice_id") or row.get("step_id") or "").lower()
    text = " ".join((logical, title, slice_id))
    if slice_kind == "loop_slice":
        if _ec._has_explicit_verifier_fields(row):
            return True
        return any(word in text for word in _LOOP_VERIFY_WORDS)
    if slice_kind == "flat":
        return any(word in text for word in _FLAT_VERIFY_WORDS)
    return False


def _definition_nodes_by_id(definition: dict | None) -> dict[str, dict]:
    index: dict[str, dict] = {}

    def walk(items: Any) -> None:
        if not isinstance(items, list):
            return
        for node in items:
            if not isinstance(node, dict):
                continue
            sid = str(node.get("step_id") or node.get("logical_step_id")
                      or node.get("id") or "").strip()
            if sid:
                index.setdefault(sid, node)
            loop = node.get("loop")
            if isinstance(loop, dict):
                walk(loop.get("body"))

    if isinstance(definition, dict):
        walk(definition.get("steps") or definition.get("children") or [])
        walk(definition.get("slices"))
    return index


def _slice_rows_for_topology(conn, workflow_id, canonical):
    """Use canonical rows exclusively when present. Legacy rows have no binding."""
    for table, source in (("workflow_slices", canonical), ("workflow_steps", None)):
        if source is None:
            try:
                source = conn.execute(
                    f"SELECT * FROM {table} WHERE workflow_id=? ORDER BY rowid",
                    (workflow_id,)).fetchall()
            except sqlite3.OperationalError:
                continue
        rows = []
        for raw in source:
            d = dict(raw)
            if table == "workflow_slices":
                sid = str(d.get("slice_id") or d.get("step_id") or "")
                d["step_id"] = sid
                d["physical_logical_step_id"] = d.get("logical_step_id")
            else:
                if d.get("slice_kind") == "loop_header":
                    continue
                sid = str(d.get("step_id") or "")
            if not sid:
                continue
            d["slice_id"] = sid
            d["logical_step_id"] = d.get("logical_step_id") or d.get("body_step_id")
            d["verifier_role"] = d.get("verifier_role") or d.get("reviewer")
            d["reviewer"] = d.get("reviewer") or d.get("verifier_role")
            d["depends_on"] = _list_json(d.get("depends_on_json"))
            d["acceptance"] = _list_json(d.get("acceptance_json"))
            d["deliverables_declared"] = _list_json(d.get("deliverables_json"))
            d["slice_evidence_contract"] = _raw_slice_projection(d)
            rows.append(d)
        if rows:
            return rows
    return []


def _list_json(value: Any) -> list:
    if isinstance(value, list):
        return list(value)
    if not value:
        return []
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return []
    return list(parsed) if isinstance(parsed, list) else []


def _deliverable_refs_from_declarations(raw: Any) -> list[str]:
    refs: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = str(item.get("ref") or item.get("path") or "").strip()
        else:
            text = ""
        if text and text not in refs:
            refs.append(text)
    return refs


def _is_synthetic_scope_row(row: dict) -> bool:
    sid = str(row.get("slice_id") or "")
    logical = str(row.get("logical_step_id") or "")
    title = str(row.get("title") or "")
    return bool(
        sid.endswith(".scope") or logical == "scope"
        or (str(row.get("slice_kind") or "") == "flat"
            and "切片范围" in title))


def _is_synthetic_auxiliary_row(row: dict) -> bool:
    """Generated static-slice scope/fix/verify2 rows are structural phases."""
    sid = str(row.get("slice_id") or "")
    return bool(
        _is_synthetic_scope_row(row)
        or sid.endswith(".fix") or sid.endswith(".verify2"))


def _row_ancestors(row: dict, by_id: dict[str, dict]) -> set[str]:
    found: set[str] = set()
    stack = list(row.get("depends_on") or [])
    while stack:
        current = str(stack.pop())
        if current in found or current not in by_id:
            continue
        found.add(current)
        stack.extend(by_id[current].get("depends_on") or [])
    return found


def _topology_roles(rows: list[dict]) -> tuple[
        set[str], dict[str, list[str]], dict[str, set[str]]]:
    """Return (verify slice ids, producer -> consumers, verify -> ancestors)."""
    by_id = {str(r["slice_id"]): r for r in rows}
    verify_ids: set[str] = set()
    ancestors_by_verify: dict[str, set[str]] = {}
    consumers: dict[str, list[str]] = {}
    for row in rows:
        sid = str(row["slice_id"])
        projection = row.get("slice_evidence_contract")
        looks = row_looks_like_verifier(row)
        if not looks and isinstance(projection, dict) and isinstance(
                projection.get("verification_contract"), dict):
            looks = True
        if looks:
            verify_ids.add(sid)
            ancestors = _row_ancestors(row, by_id)
            ancestors_by_verify[sid] = ancestors
            for ancestor in ancestors:
                producer = by_id.get(ancestor)
                if producer is None:
                    continue
                if ancestor in verify_ids:
                    continue
                if str(producer.get("kind") or "task") in (
                        "decision", "plan_slices", "split_plan"):
                    continue
                if _is_synthetic_scope_row(producer):
                    continue
                if row_looks_like_verifier(producer):
                    continue
                bucket = consumers.setdefault(ancestor, [])
                if sid not in bucket:
                    bucket.append(sid)
    return verify_ids, consumers, ancestors_by_verify


def _resolve_ref_slice(token: str, *, verify_row: dict, rows: list[dict],
                       ancestors: set[str], by_id: dict) -> dict | None:
    token = str(token or "").strip()
    if not token:
        return None
    if token in by_id and token != verify_row.get("slice_id"):
        return by_id[token]
    cycle_id = verify_row.get("cycle_id")
    logical_matches = [
        r for r in rows
        if str(r.get("logical_step_id") or "") == token
        and str(r["slice_id"]) != str(verify_row.get("slice_id"))
        and (not cycle_id or r.get("cycle_id") == cycle_id)
    ]
    if logical_matches:
        return logical_matches[0]
    prefix_matches = [
        r for r in rows
        if (str(r["slice_id"]).startswith(token + ".")
            or str(r["slice_id"]).endswith("." + token))
        and str(r["slice_id"]) != str(verify_row.get("slice_id"))
        and not row_looks_like_verifier(r)
        and (not cycle_id or r.get("cycle_id") in (cycle_id, None))
    ]
    if prefix_matches:
        for item in prefix_matches:
            if str(item["slice_id"]) in ancestors:
                return item
        return prefix_matches[0]
    return None


def acceptance_contract_binding(conn: sqlite3.Connection, workflow_id: str,
                                slice_id: str | None) -> dict:
    """Contract references bound into engine Acceptance Evidence details."""
    if not slice_id:
        return {}
    try:
        contract = runtime_slice_contract(conn, workflow_id, slice_id)
    except Exception:  # noqa: BLE001 — binding is best-effort metadata
        return {}
    if not isinstance(contract, dict) or contract.get("missing_structured"):
        return {}
    refs: dict[str, Any] = {
        "origin": contract.get("origin"),
        "requirement_ids": [
            item.get("id") for item in (contract.get("requirements") or [])
            if item.get("id")],
        "consumers": list(contract.get("consumers") or []),
    }
    if isinstance(contract.get("verification_contract"), dict):
        refs["verification_contract"] = copy.deepcopy(
            contract["verification_contract"])
    if isinstance(contract.get("candidate_policy"), dict):
        refs["candidate_policy"] = copy.deepcopy(
            contract["candidate_policy"])
    out: dict[str, Any] = {"contract_refs": refs}
    if contract.get("contract_hash"):
        out["contract_hash"] = contract["contract_hash"]
    return out


def runtime_slice_contract(conn: sqlite3.Connection, workflow_id: str,
                           slice_id: str | None) -> dict | None:
    """Resolve the effective runtime Slice Evidence/Verification Contract.

    Structured contracts come from the persisted execution projection (#502) or
    the approved definition (flat slices). Legacy slices without any structured
    contract derive a minimal compatibility contract from dependency topology
    (never written back to the historical definition).
    """
    if not workflow_id or not slice_id:
        return None
    return ContractSnapshot(conn, workflow_id).resolve(slice_id)


def workflow_definition(conn: sqlite3.Connection, workflow_id: str) -> dict:
    try:
        wf_row = conn.execute(
            "SELECT definition_json FROM workflows WHERE id=?",
            (workflow_id,)).fetchone()
    except sqlite3.OperationalError:
        wf_row = None
    definition = {}
    if wf_row is not None and wf_row["definition_json"]:
        try:
            parsed_def = json.loads(wf_row["definition_json"])
        except (TypeError, ValueError):
            parsed_def = {}
        if isinstance(parsed_def, dict):
            definition = parsed_def
    return definition


class ContractSnapshot:
    """One Workflow's graph and approved definition for a single read pass."""

    def __init__(self, conn: sqlite3.Connection, workflow_id: str, *, canonical=None):
        self.workflow_id = workflow_id
        self.definition = workflow_definition(conn, workflow_id)
        self.structured = _ec.tree_has_contract_fields(self.definition)
        self.nodes = _definition_nodes_by_id(self.definition)
        self.rows = _slice_rows_for_topology(conn, workflow_id, canonical)
        self.by_id = {r["slice_id"]: r for r in self.rows}
        self.roles = _topology_roles(self.rows)

    def ordered_ancestors(self, slice_id: str) -> list[str]:
        row = self.by_id.get(slice_id)
        if not row:
            return []
        ancestors = self.roles[2].get(slice_id)
        if ancestors is None:
            ancestors = _row_ancestors(row, self.by_id)
        return [sid for sid in self.by_id if sid in ancestors]

    def resolve(self, slice_id: str | None) -> dict | None:
        row = self.by_id.get(slice_id)
        return _resolve_contract(self, row) if row else None


def _resolve_contract(snapshot: ContractSnapshot, row: dict) -> dict:
    workflow_id = snapshot.workflow_id
    rows, by_id = snapshot.rows, snapshot.by_id
    contract_tree, definition_nodes = snapshot.structured, snapshot.nodes
    verify_ids, consumers_map, ancestors_by_verify = snapshot.roles
    sid = str(row["slice_id"])
    is_verify = sid in verify_ids or row_looks_like_verifier(row)
    consumers = list(consumers_map.get(sid) or [])
    projection = row.get("slice_evidence_contract")
    origin = "slice_projection"
    if not isinstance(projection, dict):
        node = definition_nodes.get(sid)
        if node is None and row.get("logical_step_id"):
            node = definition_nodes.get(str(row["logical_step_id"]))
        if isinstance(node, dict) and _ec._node_has_contract_fields(node):
            projection = _ec.materialize_flat_slice_contract(
                node, workflow_id=workflow_id, slice_id=sid)
            origin = "definition"
    if isinstance(projection, dict):
        out = copy.deepcopy(projection)
        out["origin"] = origin
        out["compat"] = False
        out["missing_structured"] = False
        out["is_verify"] = bool(
            isinstance(out.get("verification_contract"), dict) or is_verify)
        out["consumers"] = consumers
        step_deliverables = list(out.get("step_deliverables") or [])
        for ref in _deliverable_refs_from_declarations(
                row.get("deliverables_declared")):
            if ref not in step_deliverables:
                step_deliverables.append(ref)
        out["step_deliverables"] = step_deliverables
        out["contract_hash"] = out.get("contract_hash") or _ec.contract_hash(out)
        out["expected_evidence"] = _resolve_expected_evidence(
            out, row, rows, ancestors_by_verify.get(sid) or set(),
            workflow_id=workflow_id, definition_nodes=definition_nodes,
            by_id=by_id)
        return out

    # No structured contract found for this Slice.
    non_producer = bool(
        str(row.get("kind") or "task") in (
            "decision", "plan_slices", "split_plan")
        or str(row.get("slice_kind") or "") in (
            "decision_gate", "split_plan", "loop_header")
        or _is_synthetic_auxiliary_row(row))
    if contract_tree and non_producer:
        return {
            "slice_id": sid,
            "origin": "non_producer",
            "compat": False,
            "missing_structured": False,
            "is_verify": False,
            "requirements": [],
            "candidate_policy": None,
            "verification_contract": None,
            "step_deliverables": [],
            "consumers": [],
            "expected_evidence": [],
            "contract_hash": None,
        }
    if contract_tree:
        # A contract-bearing approved workflow must never fall back to the
        # legacy topology compatibility branch: every non-producer Slice needs
        # a structured contract (new workflows are rejected at draft time).
        return {
            "slice_id": sid,
            "origin": "missing_structured",
            "compat": False,
            "missing_structured": True,
            "is_verify": is_verify,
            "requirements": [],
            "candidate_policy": None,
            "verification_contract": None,
            "step_deliverables": [],
            "consumers": consumers,
            "expected_evidence": [],
            "contract_hash": None,
        }

    # Legacy topology-derived compatibility contract (execution projection only).
    declared_deliverables = _deliverable_refs_from_declarations(
        row.get("deliverables_declared"))
    compat_required = bool(consumers)
    requirements: list[dict] = []
    if compat_required and not is_verify:
        requirements.append({
            "id": "E1",
            "kind": "file",
            "kinds": list(EVIDENCE_KINDS),
            "description": (
                "提交真实可解析的 Agent Evidence（文件/产物/任务/URL），"
                "覆盖本 Slice 的验收标准并提供可复现依据"),
            "acceptance_refs": list(row.get("acceptance") or []) or ["验收"],
            "deliverables": list(declared_deliverables),
        })
    policy = None
    if consumers and not is_verify:
        policy = {
            "required": True,
            "allowed_kinds": list(CANDIDATE_KINDS),
            "preferred_kind": "manifest" if len(declared_deliverables) > 1
            else "artifact",
            "source": "deliverables" if declared_deliverables else "evidence",
        }
    verification = None
    if is_verify:
        upstream = []
        for ancestor in snapshot.ordered_ancestors(sid):
            producer = by_id.get(ancestor)
            if producer is None or row_looks_like_verifier(producer):
                continue
            if str(producer.get("kind") or "task") in (
                    "decision", "plan_slices", "split_plan"):
                continue
            if _is_synthetic_scope_row(producer):
                continue
            upstream.append(producer)
        verification = {
            "contract_version": CONTRACT_VERSION,
            "required_evidence_refs": [
                {"step_id": str(p["slice_id"]), "requirement_id": "E1"}
                for p in upstream
            ],
            "acceptance_refs": list(row.get("acceptance") or []),
            "acceptance_refs_present": bool(row.get("acceptance")),
            "method": "逐项核对上游真实 Agent Evidence、交付物与不可变 Candidate，并独立复现验收标准",
            "verifier_role": (str(row.get("verifier_role") or "").strip()
                              or None),
        }
    out = {
        "contract_version": CONTRACT_VERSION,
        "workflow_id": workflow_id,
        "slice_id": sid,
        "loop_item_id": row.get("loop_item_id"),
        "cycle_key": row.get("cycle_key") or "",
        "logical_step_id": row.get("logical_step_id") or sid,
        "evidence_required": bool(requirements),
        "requirements": requirements,
        "candidate_policy": policy,
        "verification_contract": verification,
        "step_deliverables": list(declared_deliverables),
        "origin": "legacy_topology",
        "compat": True,
        "missing_structured": False,
        "is_verify": is_verify,
        "consumers": consumers,
        "lineage": {
            "template_step_id": None,
            "template_logical_step_id": row.get("logical_step_id") or sid,
            "inherited_requirement_ids": [],
            "added_requirement_ids": ["E1"] if requirements else [],
            "refined_requirement_ids": [],
            "cycle_refined": False,
            "compat": True,
        },
    }
    out["contract_hash"] = _ec.contract_hash({
        key: out[key] for key in (
            "requirements", "candidate_policy", "verification_contract")
    })
    out["expected_evidence"] = _resolve_expected_evidence(
        out, row, rows, ancestors_by_verify.get(sid) or set(),
        workflow_id=workflow_id, definition_nodes=definition_nodes,
        by_id=by_id)
    return out


def _resolve_expected_evidence(contract: dict, verify_row: dict,
                               rows: list[dict], ancestors: set[str], *,
                               workflow_id: str,
                               definition_nodes: dict | None = None,
                               by_id: dict) -> list[dict]:
    verification = contract.get("verification_contract")
    if not isinstance(verification, dict):
        return []
    # A structured cycle reference names a logical producer within this
    # cycle. Never fall through to a same-named global or unrelated slice.
    cycle_id = verify_row.get("cycle_id")
    scoped = cycle_id and contract.get("loop_step_id") and not contract.get("compat")
    local: dict[str, list[dict]] = {}
    if scoped:
        for sid in ancestors:
            row = by_id.get(sid)
            if row and row.get("cycle_id") == cycle_id and row.get("logical_step_id"):
                local.setdefault(row["logical_step_id"], []).append(row)
    out: list[dict] = []
    for ref in verification.get("required_evidence_refs") or []:
        token = str(ref.get("step_id") or "")
        rid = str(ref.get("requirement_id") or "")
        if scoped:
            logical_id = _ec.cycle_evidence_source(
                token, local, loop_step_id=contract["loop_step_id"],
                cycle_key=contract.get("cycle_key") or "")
            matches = local.get(logical_id or "", [])
            if len(matches) != 1:
                # Block preflight and submission. Passing the bare token on
                # would let the preflight reader resolve a different source.
                contract["missing_structured"] = True
                contract["origin"] = "unresolved_cycle_evidence_source"
                return []
            source = matches[0]
        else:
            source = _resolve_ref_slice(
                token, verify_row=verify_row, rows=rows, ancestors=ancestors, by_id=by_id)
        source_sid = str(source["slice_id"]) if source else token
        source_contract = None
        if source is not None:
            projection = source.get("slice_evidence_contract")
            if isinstance(projection, dict):
                source_contract = projection
            else:
                if definition_nodes and not scoped:
                    node = (definition_nodes.get(source_sid)
                            or definition_nodes.get(
                                str(source.get("logical_step_id") or "")))
                    if isinstance(node, dict) and _ec._node_has_contract_fields(node):
                        source_contract = _ec.materialize_flat_slice_contract(
                            node, workflow_id=workflow_id, slice_id=source_sid)
        req = None
        if isinstance(source_contract, dict):
            req = next(
                (item for item in source_contract.get("requirements") or []
                 if str(item.get("id") or "") == rid), None)
        out.append({
            "step_id": token,
            "slice_id": source_sid,
            "requirement_id": rid,
            "requirement": copy.deepcopy(req) if req else None,
            "candidate_policy": copy.deepcopy(
                (source_contract or {}).get("candidate_policy"))
            if isinstance(source_contract, dict) else None,
            "deliverables": list((req or {}).get("deliverables") or [])
            if isinstance(req, dict) else [],
            "source_deliverables": _deliverable_refs_from_declarations(
                (source or {}).get("deliverables_declared")),
        })
    return out
