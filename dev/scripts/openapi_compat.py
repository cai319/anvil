#!/usr/bin/env python3
"""Classify OpenAPI contract changes as additive or breaking (#485).

Usage (from the repo root or dev/):
    dev/.venv/bin/python dev/scripts/check_openapi_breaking.py
    dev/.venv/bin/python dev/scripts/check_openapi_breaking.py --base-ref origin/main
    dev/.venv/bin/python dev/scripts/check_openapi_breaking.py --json

The default baseline is ``dev/contracts/openapi_baseline.json``. Additive
changes pass automatically; breaking changes fail unless the approval registry
``dev/contracts/openapi_breaking_approvals.json`` contains an entry with the
change's stable fingerprint plus a ticket and reason.

CI passes ``--base-ref`` so the comparison is against the PR base branch even
when the same PR updates the committed baseline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Literal

SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.parents[1]
ROOT = DEV.parent
BASELINE_REL = "dev/contracts/openapi_baseline.json"
BASELINE_PATH = ROOT / BASELINE_REL
APPROVALS_PATH = DEV / "contracts" / "openapi_breaking_approvals.json"

METHODS = ("get", "post", "put", "patch", "delete", "options", "head")
Severity = Literal["breaking", "additive"]
Direction = Literal["request", "response", "both"]

# Keys that are documentation / presentation only and never affect compatibility.
_IGNORED_SCHEMA_KEYS = frozenset({
    "title", "description", "summary", "examples", "example", "default",
    "deprecated", "readOnly", "writeOnly", "externalDocs", "xml",
})


@dataclass(frozen=True)
class Change:
    severity: Severity
    code: str
    location: str
    detail: str
    path: str | None = None
    method: str | None = None

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "code": self.code,
                "location": self.location,
                "detail": self.detail,
            },
            sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def as_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "location": self.location,
            "detail": self.detail,
            "path": self.path,
            "method": self.method,
            "fingerprint": self.fingerprint,
        }


@dataclass
class _DiffContext:
    old_components: dict[str, Any]
    new_components: dict[str, Any]
    changes: list[Change] = field(default_factory=list)
    resolving_refs: set[tuple[str, str, str, str]] = field(default_factory=set)

    def add(self, severity: Severity, code: str, location: str, detail: str,
            *, path: str | None = None, method: str | None = None) -> None:
        self.changes.append(Change(
            severity=severity, code=code, location=location, detail=detail,
            path=path, method=method,
        ))


# ---- schema comparison ----------------------------------------------------


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))


def _as_schema(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _strip_schema(schema: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in schema.items() if k not in _IGNORED_SCHEMA_KEYS}


def _split_nullable(schema: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Return ``(inner, nullable)`` for common ``anyOf/oneOf [T, null]`` shapes."""
    for key in ("anyOf", "oneOf"):
        items = schema.get(key)
        if not isinstance(items, list) or not items:
            continue
        non_null = [
            _as_schema(item) for item in items
            if not (isinstance(item, dict) and item.get("type") == "null")
        ]
        has_null = len(non_null) != len(items)
        if not has_null:
            return schema, False
        if len(non_null) == 1:
            return non_null[0], True
        if not non_null:
            return {"type": "null"}, True
        return schema, False
    if schema.get("nullable") is True:
        inner = {k: v for k, v in schema.items() if k != "nullable"}
        return inner, True
    return schema, False


def _types_of(schema: dict[str, Any]) -> set[str]:
    raw = schema.get("type")
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, list):
        return {str(item) for item in raw}
    return set()


def _component_for_ref(ctx: _DiffContext, schema: dict[str, Any],
                       *, old: bool) -> dict[str, Any] | None:
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/components/schemas/"):
        return None
    name = ref.rsplit("/", 1)[-1]
    target = (ctx.old_components if old else ctx.new_components).get(name)
    return target if isinstance(target, dict) else None


def _compare_refs(ctx: _DiffContext, old_schema: dict[str, Any],
                  new_schema: dict[str, Any], direction: Direction,
                  location: str, trail: str, *, path: str | None,
                  method: str | None) -> bool:
    """Resolve ``$ref`` sides and compare the referenced schemas.

    Comparing an inline schema with a typed component (or two different
    components) must use the resolved shapes; otherwise a compatible
    untyped-object -> typed-model-with-extra-allow request change would be
    misclassified as breaking. Returns True when refs were handled.
    """
    old_ref = old_schema.get("$ref")
    new_ref = new_schema.get("$ref")
    if not (old_ref or new_ref):
        return False
    if old_ref == new_ref:
        return True
    where = f"{location}#{trail}" if trail else location
    key = (str(old_ref), str(new_ref), location, trail)
    if key in ctx.resolving_refs:
        return True
    old_target = (_component_for_ref(ctx, old_schema, old=True)
                  if old_ref else old_schema)
    new_target = (_component_for_ref(ctx, new_schema, old=False)
                  if new_ref else new_schema)
    if old_target is None or new_target is None:
        ctx.add(
            "breaking", "schema_ref_changed", where,
            f"$ref changed from {old_ref!r} to {new_ref!r}",
            path=path, method=method,
        )
        return True
    ctx.resolving_refs.add(key)
    try:
        _schema_changed(
            ctx, old_target, new_target, direction, location, trail,
            path=path, method=method,
        )
    finally:
        ctx.resolving_refs.discard(key)
    return True


def _schema_changed(ctx: _DiffContext, old: dict[str, Any], new: dict[str, Any],
                    direction: Direction, location: str, trail: str, *,
                    path: str | None = None, method: str | None = None) -> None:
    """Compare two schemas and record changes relative to ``direction``."""
    old_schema = _as_schema(old)
    new_schema = _as_schema(new)
    if not old_schema and not new_schema:
        return
    where = f"{location}#{trail}" if trail else location

    if _compare_refs(ctx, old_schema, new_schema, direction, location, trail,
                     path=path, method=method):
        return

    old_inner, old_nullable = _split_nullable(old_schema)
    new_inner, new_nullable = _split_nullable(new_schema)
    if old_nullable != new_nullable:
        if new_nullable:
            if direction == "request":
                ctx.add("additive", "schema_nullable_added", where,
                        "request schema now accepts null",
                        path=path, method=method)
            else:
                ctx.add("breaking", "schema_became_nullable", where,
                        "response/contract schema may now be null",
                        path=path, method=method)
        else:
            if direction == "request":
                ctx.add("breaking", "schema_nullable_removed", where,
                        "request schema no longer accepts null",
                        path=path, method=method)
            else:
                ctx.add("additive", "schema_nullable_removed", where,
                        "response schema no longer returns null",
                        path=path, method=method)
    old_schema, new_schema = old_inner, new_inner
    if _compare_refs(ctx, old_schema, new_schema, direction, location, trail,
                     path=path, method=method):
        return

    # Remaining union shapes (e.g. Union[A, B]): compare member sets.
    for key in ("anyOf", "oneOf"):
        old_union = old_schema.get(key)
        new_union = new_schema.get(key)
        if isinstance(old_union, list) or isinstance(new_union, list):
            old_members = {_canonical(_strip_schema(_as_schema(m)))
                           for m in (old_union or [])}
            new_members = {_canonical(_strip_schema(_as_schema(m)))
                           for m in (new_union or [])}
            removed = sorted(old_members - new_members)
            added = sorted(new_members - old_members)
            for member in removed:
                ctx.add("breaking", "schema_union_member_removed", where,
                        f"{key} member removed: {member}",
                        path=path, method=method)
            for member in added:
                ctx.add("additive", "schema_union_member_added", where,
                        f"{key} member added: {member}",
                        path=path, method=method)
            return

    # ``allOf`` composition: compare canonical member lists.
    if "allOf" in old_schema or "allOf" in new_schema:
        old_all = [_strip_schema(_as_schema(m)) for m in old_schema.get("allOf", [])]
        new_all = [_strip_schema(_as_schema(m)) for m in new_schema.get("allOf", [])]
        if [_canonical(m) for m in old_all] != [_canonical(m) for m in new_all]:
            ctx.add("breaking", "schema_allof_changed", where,
                    "allOf composition changed", path=path, method=method)
        return

    old_types = _types_of(old_schema)
    new_types = _types_of(new_schema)
    if old_types or new_types:
        if not old_types and new_types:
            ctx.add("additive", "schema_type_added", where,
                    f"schema type added: {sorted(new_types)}",
                    path=path, method=method)
        elif old_types and not new_types:
            ctx.add("breaking", "schema_type_removed", where,
                    f"schema type removed: {sorted(old_types)}",
                    path=path, method=method)
        elif old_types != new_types:
            ctx.add("breaking", "schema_type_changed", where,
                    f"type changed from {sorted(old_types)} to {sorted(new_types)}",
                    path=path, method=method)
            return

    old_enum = old_schema.get("enum")
    new_enum = new_schema.get("enum")
    if old_enum is not None or new_enum is not None:
        old_values = list(old_enum or [])
        new_values = list(new_enum or [])
        removed = [v for v in old_values if v not in new_values]
        added = [v for v in new_values if v not in old_values]
        for value in removed:
            ctx.add("breaking", "enum_value_removed", where,
                    f"enum value removed: {value!r}",
                    path=path, method=method)
        for value in added:
            ctx.add("additive", "enum_value_added", where,
                    f"enum value added: {value!r}",
                    path=path, method=method)
        if old_enum is None and new_enum is not None:
            ctx.add("breaking", "enum_restricted", where,
                    "schema became an enum", path=path, method=method)
        elif old_enum is not None and new_enum is None:
            ctx.add("additive", "enum_widened", where,
                    "schema enum became unconstrained", path=path, method=method)

    if old_schema.get("type") == "array" or new_schema.get("type") == "array":
        old_items = old_schema.get("items")
        new_items = new_schema.get("items")
        if old_items is not None and new_items is not None:
            _schema_changed(ctx, old_items, new_items, direction, location,
                            f"{trail}.items" if trail else "items",
                            path=path, method=method)
        elif old_items is not None and new_items is None:
            ctx.add("breaking", "array_items_removed", where,
                    "array items schema removed", path=path, method=method)
        elif old_items is None and new_items is not None:
            ctx.add("additive", "array_items_typed", where,
                    "array items schema added", path=path, method=method)

    # Object property comparison.
    old_props = old_schema.get("properties")
    new_props = new_schema.get("properties")
    if isinstance(old_props, dict) or isinstance(new_props, dict):
        old_props = old_props if isinstance(old_props, dict) else {}
        new_props = new_props if isinstance(new_props, dict) else {}
        old_required = set(old_schema.get("required") or [])
        new_required = set(new_schema.get("required") or [])
        for name in sorted(set(old_props) - set(new_props)):
            ctx.add("breaking", "property_removed", where,
                    f"property '{name}' removed", path=path, method=method)
        for name in sorted(set(new_props) - set(old_props)):
            if direction in ("request", "both") and name in new_required:
                ctx.add("breaking", "required_property_added", where,
                        f"required property '{name}' added",
                        path=path, method=method)
            else:
                ctx.add("additive", "property_added", where,
                        f"property '{name}' added", path=path, method=method)
        for name in sorted(set(old_props) & set(new_props)):
            was_required = name in old_required
            is_required = name in new_required
            if was_required != is_required:
                child = f"{trail}.{name}" if trail else name
                if direction == "request":
                    if is_required:
                        ctx.add("breaking", "property_became_required", location,
                                f"property '{child}' became required",
                                path=path, method=method)
                    else:
                        ctx.add("additive", "property_became_optional", location,
                                f"property '{child}' became optional",
                                path=path, method=method)
                elif direction == "response":
                    if is_required:
                        ctx.add("additive",
                                "response_property_became_required", location,
                                f"response property '{child}' became required",
                                path=path, method=method)
                    else:
                        ctx.add("breaking",
                                "response_property_became_optional", location,
                                f"response property '{child}' became optional",
                                path=path, method=method)
                else:
                    ctx.add("breaking", "property_required_changed", location,
                            f"property '{child}' required changed "
                            f"from {was_required} to {is_required}",
                            path=path, method=method)
            child = f"{trail}.{name}" if trail else name
            _schema_changed(ctx, old_props[name], new_props[name], direction,
                            location, child, path=path, method=method)

        old_extra = old_schema.get("additionalProperties")
        new_extra = new_schema.get("additionalProperties")
        if old_extra != new_extra:
            if old_extra in (None, False) and new_extra not in (None, False):
                ctx.add("additive", "additional_properties_added", where,
                        "additionalProperties enabled",
                        path=path, method=method)
            elif old_extra not in (None, False) and new_extra in (None, False):
                ctx.add("breaking", "additional_properties_removed", where,
                        "additionalProperties disallowed",
                        path=path, method=method)

    if old_schema.get("format") and new_schema.get("format") \
            and old_schema.get("format") != new_schema.get("format"):
        ctx.add("breaking", "schema_format_changed", where,
                f"format changed from {old_schema.get('format')!r} "
                f"to {new_schema.get('format')!r}",
                path=path, method=method)


def _collect_refs(value: Any, out: set[str]) -> None:
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            out.add(ref.rsplit("/", 1)[-1])
        for item in value.values():
            _collect_refs(item, out)
    elif isinstance(value, list):
        for item in value:
            _collect_refs(item, out)


def _component_directions(spec: dict[str, Any]) -> dict[str, Direction]:
    request_refs: set[str] = set()
    response_refs: set[str] = set()
    for item in (spec.get("paths") or {}).values():
        if not isinstance(item, dict):
            continue
        for method in METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            for param in operation.get("parameters") or []:
                if isinstance(param, dict):
                    _collect_refs(param.get("schema"), request_refs)
            body = operation.get("requestBody")
            if isinstance(body, dict):
                for media in (body.get("content") or {}).values():
                    if isinstance(media, dict):
                        _collect_refs(media.get("schema"), request_refs)
            for response in (operation.get("responses") or {}).values():
                if isinstance(response, dict):
                    for media in (response.get("content") or {}).values():
                        if isinstance(media, dict):
                            _collect_refs(media.get("schema"), response_refs)
    directions: dict[str, Direction] = {}
    for name in request_refs | response_refs:
        if name in request_refs and name in response_refs:
            directions[name] = "both"
        elif name in request_refs:
            directions[name] = "request"
        else:
            directions[name] = "response"
    return directions


# ---- operation comparison -------------------------------------------------


def _param_map(operation: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for param in operation.get("parameters") or []:
        if isinstance(param, dict) and param.get("name"):
            out[(str(param.get("in") or "query"), str(param["name"]))] = param
    return out


def _compare_media(
    ctx: _DiffContext, old_media: dict[str, Any], new_media: dict[str, Any],
    direction: Direction, location: str, *, path: str, method: str,
    prefix: str,
) -> None:
    for content_type in sorted(set(old_media) - set(new_media)):
        ctx.add(
            "breaking", "media_type_removed", location,
            f"{prefix} content type {content_type!r} removed",
            path=path, method=method,
        )
    for content_type in sorted(set(new_media) - set(old_media)):
        ctx.add(
            "additive", "media_type_added", location,
            f"{prefix} content type {content_type!r} added",
            path=path, method=method,
        )
    for content_type in sorted(set(old_media) & set(new_media)):
        old_media_obj = _as_schema(old_media.get(content_type))
        new_media_obj = _as_schema(new_media.get(content_type))
        _schema_changed(
            ctx, old_media_obj.get("schema"), new_media_obj.get("schema"),
            direction, location,
            f"{prefix}:{content_type}", path=path, method=method,
        )


def _compare_operation(
    ctx: _DiffContext, method: str, path: str,
    old: dict[str, Any], new: dict[str, Any],
) -> None:
    location = f"{method.upper()} {path}"

    old_params = _param_map(old)
    new_params = _param_map(new)
    for key in sorted(set(old_params) - set(new_params)):
        ctx.add("breaking", "parameter_removed", location,
                f"parameter {key[1]!r} ({key[0]}) removed", path=path, method=method)
    for key in sorted(set(new_params) - set(old_params)):
        param = new_params[key]
        if param.get("required"):
            ctx.add("breaking", "required_parameter_added", location,
                    f"required parameter {key[1]!r} ({key[0]}) added",
                    path=path, method=method)
        else:
            ctx.add("additive", "optional_parameter_added", location,
                    f"optional parameter {key[1]!r} ({key[0]}) added",
                    path=path, method=method)
    for key in sorted(set(old_params) & set(new_params)):
        old_param, new_param = old_params[key], new_params[key]
        old_req, new_req = bool(old_param.get("required")), bool(new_param.get("required"))
        if old_req != new_req:
            if new_req:
                ctx.add("breaking", "parameter_became_required", location,
                        f"parameter {key[1]!r} ({key[0]}) became required",
                        path=path, method=method)
            else:
                ctx.add("additive", "parameter_became_optional", location,
                        f"parameter {key[1]!r} ({key[0]}) became optional",
                        path=path, method=method)
        _schema_changed(
            ctx, old_param.get("schema"), new_param.get("schema"),
            "request", location, f"parameter:{key[0]}:{key[1]}",
            path=path, method=method,
        )

    old_body = old.get("requestBody")
    new_body = new.get("requestBody")
    if old_body is not None and new_body is None:
        ctx.add("breaking", "request_body_removed", location,
                "request body removed", path=path, method=method)
    elif old_body is None and new_body is not None:
        if isinstance(new_body, dict) and new_body.get("required"):
            ctx.add("breaking", "required_request_body_added", location,
                    "required request body added", path=path, method=method)
        else:
            ctx.add("additive", "optional_request_body_added", location,
                    "optional request body added", path=path, method=method)
    elif isinstance(old_body, dict) and isinstance(new_body, dict):
        old_req = bool(old_body.get("required"))
        new_req = bool(new_body.get("required"))
        if old_req != new_req:
            if new_req:
                ctx.add("breaking", "request_body_became_required", location,
                        "request body became required",
                        path=path, method=method)
            else:
                ctx.add("additive", "request_body_became_optional", location,
                        "request body became optional",
                        path=path, method=method)
        _compare_media(
            ctx, old_body.get("content") or {}, new_body.get("content") or {},
            "request", location, path=path, method=method, prefix="request",
        )

    old_responses = old.get("responses") or {}
    new_responses = new.get("responses") or {}
    for status in sorted(set(old_responses) - set(new_responses)):
        ctx.add("breaking", "response_removed", location,
                f"response status {status!r} removed",
                path=path, method=method)
    for status in sorted(set(new_responses) - set(old_responses)):
        ctx.add("additive", "response_added", location,
                f"response status {status!r} added",
                path=path, method=method)
    for status in sorted(set(old_responses) & set(new_responses)):
        old_response = _as_schema(old_responses.get(status))
        new_response = _as_schema(new_responses.get(status))
        _compare_media(
            ctx, old_response.get("content") or {},
            new_response.get("content") or {},
            "response", location, path=path, method=method,
            prefix=f"response {status}",
        )


def classify_spec_changes(old_spec: dict[str, Any],
                          new_spec: dict[str, Any]) -> list[Change]:
    """Return additive/breaking contract changes from ``old_spec`` to ``new_spec``."""
    old_components = _as_schema(old_spec.get("components")).get("schemas") or {}
    new_components = _as_schema(new_spec.get("components")).get("schemas") or {}
    ctx = _DiffContext(old_components=old_components, new_components=new_components)

    old_paths = old_spec.get("paths") or {}
    new_paths = new_spec.get("paths") or {}
    for path in sorted(set(old_paths) | set(new_paths)):
        old_item = _as_schema(old_paths.get(path))
        new_item = _as_schema(new_paths.get(path))
        for method in METHODS:
            old_op = old_item.get(method)
            new_op = new_item.get(method)
            if old_op is None and new_op is None:
                continue
            if old_op is not None and new_op is None:
                ctx.add("breaking", "operation_removed",
                        f"{method.upper()} {path}", "operation removed",
                        path=path, method=method)
            elif old_op is None and new_op is not None:
                ctx.add("additive", "operation_added",
                        f"{method.upper()} {path}", "operation added",
                        path=path, method=method)
            elif isinstance(old_op, dict) and isinstance(new_op, dict):
                _compare_operation(ctx, method, path, old_op, new_op)

    directions = _component_directions(old_spec)
    directions.update(_component_directions(new_spec))
    for name in sorted(set(old_components) - set(new_components)):
        ctx.add("breaking", "schema_removed", f"components.schemas.{name}",
                f"component schema '{name}' removed")
    for name in sorted(set(new_components) - set(old_components)):
        ctx.add("additive", "schema_added", f"components.schemas.{name}",
                f"component schema '{name}' added")
    for name in sorted(set(old_components) & set(new_components)):
        _schema_changed(
            ctx, old_components[name], new_components[name],
            directions.get(name, "both"), f"components.schemas.{name}", "",
        )

    # Deduplicate identical change tuples (e.g. shared refs reported twice).
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[Change] = []
    for change in ctx.changes:
        key = (change.severity, change.code, change.location, change.detail)
        if key in seen:
            continue
        seen.add(key)
        unique.append(change)
    # Breaking changes first, then stable by location/code.
    unique.sort(key=lambda c: (0 if c.severity == "breaking" else 1,
                               c.location, c.code, c.detail))
    return unique


# ---- approvals & reports --------------------------------------------------


def load_approvals(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else APPROVALS_PATH
    if not target.exists():
        return {"version": 1, "approved": []}
    data = json.loads(target.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {"version": 1, "approved": []}


def validate_approvals(approvals: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not isinstance(approvals, dict):
        return ["approvals file must be a JSON object"]
    if approvals.get("version") != 1:
        problems.append("approvals file must declare version=1")
    entries = approvals.get("approved")
    if not isinstance(entries, list):
        return problems + ["approvals file must contain an 'approved' list"]
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        where = f"approved[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object")
            continue
        fingerprint = entry.get("fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint.strip():
            problems.append(f"{where} missing fingerprint")
        elif fingerprint in seen:
            problems.append(f"{where} duplicate fingerprint {fingerprint}")
        else:
            seen.add(fingerprint)
        for key in ("ticket", "reason"):
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{where} missing {key}")
    return problems


def evaluate_changes(
    changes: Iterable[Change], approvals: dict[str, Any],
) -> dict[str, Any]:
    changes = list(changes)
    entries = approvals.get("approved") if isinstance(approvals, dict) else []
    approved_by_fp = {
        str(entry.get("fingerprint")): entry
        for entry in (entries or [])
        if isinstance(entry, dict) and entry.get("fingerprint")
    }
    additive = [c for c in changes if c.severity == "additive"]
    breaking = [c for c in changes if c.severity == "breaking"]
    approved = [c for c in breaking if c.fingerprint in approved_by_fp]
    unapproved = [c for c in breaking if c.fingerprint not in approved_by_fp]
    if unapproved:
        classification = "breaking"
    elif breaking:
        classification = "breaking-approved"
    elif additive:
        classification = "additive"
    else:
        classification = "none"
    return {
        "ok": not unapproved,
        "classification": classification,
        "additive_count": len(additive),
        "breaking_count": len(breaking),
        "approved_breaking_count": len(approved),
        "unapproved_breaking_count": len(unapproved),
        "additive": additive,
        "breaking": breaking,
        "approved_breaking": approved,
        "unapproved_breaking": unapproved,
        "changes": changes,
    }


# ---- baseline helpers -----------------------------------------------------


def build_current_spec() -> dict[str, Any]:
    """Build the live OpenAPI spec via the shared sync helper."""
    if __package__:
        from . import sync_openapi
    else:  # direct script execution
        import sync_openapi  # type: ignore[no-redef]
    return sync_openapi.build_spec()


def write_baseline(spec: dict[str, Any], path: Path | str | None = None) -> Path:
    target = Path(path) if path else BASELINE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    # Preserve the live spec insertion order so the committed baseline can also
    # drive the frontend schema drift check (openapi-typescript preserves order).
    payload = json.dumps(spec, ensure_ascii=False, separators=(",", ":"))
    target.write_text(payload + "\n", encoding="utf-8")
    return target


def load_json_spec(path: Path | str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_base_from_git(ref: str) -> dict[str, Any] | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{ref}:{BASELINE_REL}"],
            check=True, capture_output=True, text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    return json.loads(completed.stdout)


def resolve_base_spec(
    *, base: Path | None = None, base_ref: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    if base is not None:
        return load_json_spec(base), f"file:{base}"
    if base_ref:
        spec = load_base_from_git(base_ref)
        if spec is not None:
            return spec, f"git:{base_ref}:{BASELINE_REL}"
        if BASELINE_PATH.exists():
            return load_json_spec(BASELINE_PATH), f"fallback:{BASELINE_PATH}"
        return None, f"git:{base_ref}:{BASELINE_REL}"
    spec = load_base_from_git("HEAD")
    if spec is not None:
        return spec, f"git:HEAD:{BASELINE_REL}"
    if BASELINE_PATH.exists():
        return load_json_spec(BASELINE_PATH), f"file:{BASELINE_PATH}"
    return None, "none"


# ---- CLI ------------------------------------------------------------------


def _change_line(change: Change) -> str:
    if change.path and change.method:
        return (f"[{change.severity}] {change.code}: "
                f"{change.method.upper()} {change.path} — {change.detail} "
                f"(fingerprint {change.fingerprint})")
    return (f"[{change.severity}] {change.code}: {change.location} — "
            f"{change.detail} (fingerprint {change.fingerprint})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Classify OpenAPI changes and gate unapproved breaking ones.")
    parser.add_argument("--base", type=Path, default=None,
                        help="baseline OpenAPI JSON file")
    parser.add_argument("--base-ref", default=None,
                        help="git ref whose committed baseline to compare against")
    parser.add_argument("--current", type=Path, default=None,
                        help="current OpenAPI JSON file (default: build live spec)")
    parser.add_argument("--approvals", type=Path, default=APPROVALS_PATH,
                        help="breaking-change approval registry")
    parser.add_argument("--json", action="store_true",
                        help="emit a machine-readable report")
    args = parser.parse_args(argv)

    base_spec, base_source = resolve_base_spec(
        base=args.base, base_ref=args.base_ref)
    if base_spec is None:
        message = f"OpenAPI baseline not found ({base_source}); skipping breaking check"
        if args.json:
            print(json.dumps({
                "ok": True, "classification": "no-baseline",
                "base_source": base_source, "message": message,
                "additive_count": 0, "breaking_count": 0,
                "approved_breaking_count": 0,
                "unapproved_breaking_count": 0,
                "changes": [], "unapproved_breaking": [],
                "approved_breaking": [],
            }, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 0

    current_spec = (load_json_spec(args.current) if args.current is not None
                    else build_current_spec())
    approvals = load_approvals(args.approvals)
    problems = validate_approvals(approvals)
    if problems:
        for problem in problems:
            print(f"invalid approvals: {problem}", file=sys.stderr)
        return 2

    changes = classify_spec_changes(base_spec, current_spec)
    report = evaluate_changes(changes, approvals)
    report["base_source"] = base_source

    if args.json:
        print(json.dumps({
            "ok": report["ok"],
            "classification": report["classification"],
            "base_source": base_source,
            "additive_count": report["additive_count"],
            "breaking_count": report["breaking_count"],
            "approved_breaking_count": report["approved_breaking_count"],
            "unapproved_breaking_count": report["unapproved_breaking_count"],
            "changes": [c.as_dict() for c in report["changes"]],
            "unapproved_breaking": [c.as_dict() for c in report["unapproved_breaking"]],
            "approved_breaking": [c.as_dict() for c in report["approved_breaking"]],
        }, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    print(f"OpenAPI compatibility vs {base_source}: "
          f"classification={report['classification']} "
          f"additive={report['additive_count']} "
          f"breaking={report['breaking_count']} "
          f"approved_breaking={report['approved_breaking_count']} "
          f"unapproved_breaking={report['unapproved_breaking_count']}")
    for change in report["changes"]:
        if change.severity == "breaking":
            print(_change_line(change))
    if not report["ok"]:
        print(
            "\nUnapproved breaking OpenAPI changes detected. Either make the "
            "change additive or record each fingerprint in "
            f"{APPROVALS_PATH.relative_to(ROOT)} with a ticket and reason.",
            file=sys.stderr,
        )
        for change in report["unapproved_breaking"]:
            print(
                json.dumps({
                    "fingerprint": change.fingerprint,
                    "ticket": "#<issue>",
                    "reason": "<why this breaking change is approved>",
                    "code": change.code,
                    "location": change.location,
                }, ensure_ascii=False),
                file=sys.stderr,
            )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
