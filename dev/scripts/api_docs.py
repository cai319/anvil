"""Generate tag-grouped API reference documentation from OpenAPI (#485).

The generator reads the live OpenAPI document plus
``dev/contracts/api_docs_metadata.json`` (tag descriptions, state-transition
tables, idempotency notes, example overrides, error examples) and writes:

- ``docs/api-reference.md`` — index, error schema, state transitions;
- ``docs/api/<tag>.md`` — one page per OpenAPI tag.

``--check`` (via ``gen_api_docs.py``) verifies checked-in markdown matches the
generated output.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

SCRIPT = Path(__file__).resolve()
DEV = SCRIPT.parents[1]
ROOT = DEV.parent
BACKEND = DEV / "backend"
METADATA_PATH = DEV / "contracts" / "api_docs_metadata.json"
DOCS_ROOT = ROOT / "docs"
INDEX_REL = "docs/api-reference.md"
API_DIR_REL = "docs/api"

METHODS = ("get", "post", "put", "patch", "delete", "options", "head")
AUTH_HEADERS = frozenset({"X-Anvil-Session", "X-Anvil-Role"})
IDEMPOTENCY_KINDS = frozenset({"idempotent", "keyed", "non_idempotent"})
GENERATE_HINT = (
    "run: cd dev && .venv/bin/python scripts/gen_api_docs.py"
)
_HEADER = (
    "<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->\n"
    "<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->\n"
    f"<!-- Regenerate: {GENERATE_HINT} -->\n"
)

_STATUS_LABELS = {
    "idempotent": "Idempotent",
    "keyed": "Idempotent (idempotency key)",
    "non_idempotent": "Non-idempotent",
}
_SENSITIVE_FORMATS = {
    "date-time": "2026-01-01T00:00:00+00:00",
    "date": "2026-01-01",
    "uuid": "00000000-0000-0000-0000-000000000000",
    "email": "user@example.com",
    "uri": "https://example.com",
    "url": "https://example.com",
    "hostname": "example.com",
    "ipv4": "127.0.0.1",
    "ipv6": "::1",
    "byte": "c3RyaW5n",
}


# ---- metadata -------------------------------------------------------------


def load_metadata(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else METADATA_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _vocab_table() -> dict[str, tuple[str, ...]]:
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    from anvil import status_vocab

    return {
        "TASK_STATUSES": status_vocab.TASK_STATUSES,
        "RUN_STATUSES": status_vocab.RUN_STATUSES,
        "WORKFLOW_STATUSES": status_vocab.WORKFLOW_STATUSES,
        "WORKFLOW_STEP_STATUSES": status_vocab.WORKFLOW_STEP_STATUSES,
        "CYCLE_STATUSES": status_vocab.CYCLE_STATUSES,
        "SPLIT_PLAN_STATUSES": status_vocab.SPLIT_PLAN_STATUSES,
        "CLAIM_STATUSES": status_vocab.CLAIM_STATUSES,
        "ROLE_RUNTIME_STATUSES": status_vocab.ROLE_RUNTIME_STATUSES,
        "TASK_ROLE_STATES": status_vocab.TASK_ROLE_STATES,
        "SANDBOX_JOB_STATUSES": status_vocab.SANDBOX_JOB_STATUSES,
        "BACKGROUND_JOB_STATUSES": status_vocab.BACKGROUND_JOB_STATUSES,
        "DISPATCH_STATUSES": status_vocab.DISPATCH_STATUSES,
        "FINDING_STATUSES": status_vocab.FINDING_STATUSES,
        "MENTION_STATES": status_vocab.MENTION_STATES,
    }


def spec_operations(spec: dict[str, Any]) -> list[dict[str, Any]]:
    operations: list[dict[str, Any]] = []
    for path, item in (spec.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method in METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            tags = [str(tag) for tag in (operation.get("tags") or ["untagged"])]
            operations.append({
                "path": str(path),
                "method": method,
                "tags": tags,
                "operationId": str(operation.get("operationId") or ""),
                "summary": str(operation.get("summary") or ""),
                "description": str(operation.get("description") or ""),
                "parameters": operation.get("parameters") or [],
                "requestBody": operation.get("requestBody"),
                "responses": operation.get("responses") or {},
                "raw": operation,
            })
    operations.sort(key=lambda op: (op["path"], METHODS.index(op["method"])))
    return operations


def spec_tags(spec: dict[str, Any]) -> list[str]:
    tags: set[str] = set()
    for operation in spec_operations(spec):
        tags.update(operation["tags"])
    return sorted(tags)


def tag_filename(tag: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", tag).strip("-") or "tag"
    return f"{safe}.md"


def _operation_ids(spec: dict[str, Any]) -> set[str]:
    return {op["operationId"] for op in spec_operations(spec) if op["operationId"]}


def validate_metadata(spec: dict[str, Any], metadata: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not isinstance(metadata, dict):
        return ["metadata must be a JSON object"]
    if metadata.get("version") != 1:
        problems.append("metadata must declare version=1")

    tags = spec_tags(spec)
    tag_set = set(tags)
    meta_tags = metadata.get("tags")
    if not isinstance(meta_tags, dict):
        problems.append("metadata.tags must be an object")
        meta_tags = {}
    for tag in sorted(tag_set - set(meta_tags)):
        problems.append(f"missing tag metadata for OpenAPI tag {tag!r}")
    for tag in sorted(set(meta_tags) - tag_set):
        problems.append(f"stale tag metadata {tag!r} (not present in OpenAPI tags)")
    for tag, entry in sorted(meta_tags.items()):
        if not isinstance(entry, dict):
            problems.append(f"tag metadata {tag!r} must be an object")
            continue
        for key in ("title", "description"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                problems.append(f"tag metadata {tag!r} missing {key}")

    vocab = _vocab_table()
    transitions = metadata.get("state_transitions")
    if not isinstance(transitions, list):
        problems.append("metadata.state_transitions must be a list")
        transitions = []
    seen_entities: set[str] = set()
    for index, entry in enumerate(transitions):
        where = f"state_transitions[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object")
            continue
        entity = entry.get("entity")
        if not isinstance(entity, str) or not entity:
            problems.append(f"{where} missing entity")
        elif entity in seen_entities:
            problems.append(f"{where} duplicate entity {entity!r}")
        else:
            seen_entities.add(entity)
        vocab_name = entry.get("vocab")
        if vocab_name not in vocab:
            problems.append(f"{where} unknown vocab {vocab_name!r}")
            states: tuple[str, ...] = ()
        else:
            states = vocab[vocab_name]
        entry_tags = entry.get("tags")
        if not isinstance(entry_tags, list) or not entry_tags:
            problems.append(f"{where} must list tags")
        else:
            for tag in entry_tags:
                if tag not in tag_set:
                    problems.append(f"{where} references unknown tag {tag!r}")
        steps = entry.get("transitions")
        if not isinstance(steps, list) or not steps:
            problems.append(f"{where} must list transitions")
            steps = []
        for step_index, step in enumerate(steps):
            swhere = f"{where}.transitions[{step_index}]"
            if not isinstance(step, dict):
                problems.append(f"{swhere} must be an object")
                continue
            for key in ("from", "to"):
                value = step.get(key)
                if states and value not in states:
                    problems.append(
                        f"{swhere} {key}={value!r} not in {vocab_name}")
            if not isinstance(step.get("trigger"), str) or not step["trigger"].strip():
                problems.append(f"{swhere} missing trigger")

    op_ids = _operation_ids(spec)
    idempotency = metadata.get("idempotency")
    if not isinstance(idempotency, dict):
        problems.append("metadata.idempotency must be an object")
        idempotency = {}
    for op_id, entry in sorted(idempotency.items()):
        if op_id not in op_ids:
            problems.append(f"idempotency override references unknown operationId {op_id!r}")
        if not isinstance(entry, dict):
            problems.append(f"idempotency override {op_id!r} must be an object")
            continue
        if entry.get("kind") not in IDEMPOTENCY_KINDS:
            problems.append(
                f"idempotency override {op_id!r} has invalid kind {entry.get('kind')!r}")
        if not isinstance(entry.get("description"), str) or not entry["description"].strip():
            problems.append(f"idempotency override {op_id!r} missing description")

    examples = metadata.get("examples")
    if not isinstance(examples, dict):
        problems.append("metadata.examples must be an object")
        examples = {}
    for op_id, entry in sorted(examples.items()):
        if op_id not in op_ids:
            problems.append(f"example override references unknown operationId {op_id!r}")
        if not isinstance(entry, dict):
            problems.append(f"example override {op_id!r} must be an object")
            continue
        for key in ("request", "response"):
            if key in entry:
                try:
                    json.dumps(entry[key], ensure_ascii=False)
                except (TypeError, ValueError):
                    problems.append(f"example override {op_id!r} {key} is not JSON serializable")

    errors = metadata.get("errors")
    if not isinstance(errors, dict):
        problems.append("metadata.errors must be an object")
    else:
        for status, description in errors.items():
            if not str(status).isdigit():
                problems.append(f"metadata.errors has non-numeric status {status!r}")
            if not isinstance(description, str) or not description.strip():
                problems.append(f"metadata.errors[{status!r}] missing description")

    error_examples = metadata.get("error_examples", [])
    if not isinstance(error_examples, list):
        problems.append("metadata.error_examples must be a list")
    else:
        for index, entry in enumerate(error_examples):
            where = f"error_examples[{index}]"
            if not isinstance(entry, dict):
                problems.append(f"{where} must be an object")
                continue
            for key in ("title", "status", "body"):
                if key not in entry:
                    problems.append(f"{where} missing {key}")
    return problems


# ---- examples -------------------------------------------------------------


def _resolve_ref(ref: str, spec: dict[str, Any]) -> dict[str, Any] | None:
    prefix = "#/components/schemas/"
    if not ref.startswith(prefix):
        return None
    name = ref[len(prefix):]
    schemas = (spec.get("components") or {}).get("schemas") or {}
    schema = schemas.get(name)
    return schema if isinstance(schema, dict) else None


def _strip_null_branch(schema: dict[str, Any]) -> dict[str, Any]:
    for key in ("anyOf", "oneOf"):
        items = schema.get(key)
        if not isinstance(items, list) or not items:
            continue
        non_null = [
            item for item in items
            if not (isinstance(item, dict) and item.get("type") == "null")
        ]
        if not non_null:
            return {"type": "null"}
        if len(non_null) == 1 and isinstance(non_null[0], dict):
            return non_null[0]
    return schema


def _primitive_example(schema: dict[str, Any], name: str | None) -> Any:
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        for candidate in schema_type:
            if candidate != "null":
                return _primitive_example({**schema, "type": candidate}, name)
        return None
    fmt = schema.get("format")
    if schema_type == "integer":
        return 1
    if schema_type == "number":
        return 1.0
    if schema_type == "boolean":
        return True
    if schema_type == "null":
        return None
    if schema_type == "string" or schema_type is None:
        if isinstance(fmt, str) and fmt in _SENSITIVE_FORMATS:
            return _SENSITIVE_FORMATS[fmt]
        if name:
            lower = name.lower()
            if lower == "id":
                return "item-1"
            if lower.endswith("_id"):
                return f"{lower[:-3]}-1"
            if lower == "slug":
                return "example-slug"
            if lower in ("name", "title"):
                return "Example"
            if lower in ("path", "rel_path", "file"):
                return "example.txt"
        return "string"
    return "value"


def example_for_schema(
    schema: Any, spec: dict[str, Any], *, name: str | None = None,
    _seen: frozenset[str] = frozenset(), _depth: int = 0,
    _max_depth: int = 5, _max_optional: int = 6,
) -> Any:
    """Return a deterministic JSON-serializable example for an OpenAPI schema."""
    if not isinstance(schema, dict):
        return None
    if "example" in schema:
        return schema["example"]
    examples = schema.get("examples")
    if isinstance(examples, list) and examples:
        return examples[0]
    if isinstance(examples, dict) and examples:
        return next(iter(examples.values()))
    if "const" in schema:
        return schema["const"]
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]

    ref = schema.get("$ref")
    if isinstance(ref, str):
        if ref in _seen:
            return None
        target = _resolve_ref(ref, spec)
        if target is None:
            return None
        return example_for_schema(
            target, spec, name=name, _seen=_seen | {ref}, _depth=_depth,
            _max_depth=_max_depth, _max_optional=_max_optional,
        )

    schema = _strip_null_branch(schema)

    if "allOf" in schema and isinstance(schema["allOf"], list):
        merged: Any = {}
        for member in schema["allOf"]:
            value = example_for_schema(
                member, spec, name=name, _seen=_seen, _depth=_depth,
                _max_depth=_max_depth, _max_optional=_max_optional,
            )
            if isinstance(value, dict) and isinstance(merged, dict):
                merged.update(value)
            elif value is not None:
                merged = value
        return merged

    for key in ("anyOf", "oneOf"):
        choices = schema.get(key)
        if isinstance(choices, list) and choices:
            for choice in choices:
                if isinstance(choice, dict) and choice.get("type") == "null":
                    continue
                return example_for_schema(
                    choice, spec, name=name, _seen=_seen, _depth=_depth,
                    _max_depth=_max_depth, _max_optional=_max_optional,
                )
            return None

    schema_type = schema.get("type")
    properties = schema.get("properties")
    if schema_type == "object" or isinstance(properties, dict):
        props = properties if isinstance(properties, dict) else {}
        if not props:
            extra = schema.get("additionalProperties")
            if isinstance(extra, dict):
                return {"key": example_for_schema(
                    extra, spec, name="value", _seen=_seen, _depth=_depth + 1,
                    _max_depth=_max_depth, _max_optional=_max_optional,
                )}
            return {}
        if _depth >= _max_depth:
            return {}
        required = [str(item) for item in (schema.get("required") or [])]
        selected: list[str] = []
        for prop_name in props:
            if prop_name in required or len(selected) < _max_optional:
                selected.append(str(prop_name))
        out: dict[str, Any] = {}
        for prop_name in selected:
            if prop_name not in props:
                continue
            out[prop_name] = example_for_schema(
                props[prop_name], spec, name=prop_name, _seen=_seen,
                _depth=_depth + 1, _max_depth=_max_depth,
                _max_optional=_max_optional,
            )
        return out

    if schema_type == "array":
        items = schema.get("items")
        if isinstance(items, dict) and _depth < _max_depth:
            return [example_for_schema(
                items, spec, name=name, _seen=_seen, _depth=_depth + 1,
                _max_depth=_max_depth, _max_optional=_max_optional,
            )]
        return []

    return _primitive_example(schema, name)


# ---- idempotency / parameters / responses --------------------------------


def _contains_idempotency_key(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if "idempotency" in str(key).lower():
                return True
            if _contains_idempotency_key(item):
                return True
    elif isinstance(value, list):
        return any(_contains_idempotency_key(item) for item in value)
    return False


def idempotency_for(operation: dict[str, Any], metadata: dict[str, Any]) -> tuple[str, str]:
    """Return ``(label, description)`` for an operation."""
    op_id = operation["operationId"]
    override = (metadata.get("idempotency") or {}).get(op_id)
    if isinstance(override, dict):
        kind = str(override.get("kind") or "non_idempotent")
        label = _STATUS_LABELS.get(kind, kind)
        return label, str(override.get("description") or "")
    method = operation["method"]
    if method in ("get", "head", "options"):
        return ("Safe / idempotent (HTTP readonly)",
                f"HTTP {method.upper()} 是只读安全请求，重复调用不改变状态。")
    if method in ("put", "delete"):
        return ("Idempotent (HTTP method)",
                f"HTTP {method.upper()} 按 HTTP 语义幂等；重复调用最终状态一致"
                "（状态门禁可能返回 404/409）。")
    searchable = f"{operation.get('summary', '')}\n{operation.get('description', '')}"
    if "幂等" in searchable or "idempotent" in searchable.lower():
        return ("Idempotent (documented)", "端点文档声明该操作幂等；重复调用结果一致。")
    if _contains_idempotency_key(operation.get("parameters")) or \
            _contains_idempotency_key(operation.get("raw", {}).get("requestBody")):
        return ("Idempotent (idempotency key)",
                "携带相同 `idempotency_key` / `Idempotency-Key` 的重复请求会复用同一结果。")
    return ("Non-idempotent",
            "POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；"
            "调用方需基于状态检查、对象 ID 或幂等键防重。")


def _visible_parameters(operation: dict[str, Any]) -> list[dict[str, Any]]:
    visible: list[dict[str, Any]] = []
    for param in operation.get("parameters") or []:
        if not isinstance(param, dict):
            continue
        if param.get("in") == "header" and param.get("name") in AUTH_HEADERS:
            continue
        visible.append(param)
    return visible


def _schema_label(schema: Any) -> str:
    if not isinstance(schema, dict):
        return "any"
    if isinstance(schema.get("$ref"), str):
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "enum" in schema:
        values = ", ".join(str(v) for v in schema.get("enum") or [])
        return f"enum ({values})"
    if "anyOf" in schema:
        return " | ".join(_schema_label(item) for item in schema.get("anyOf") or [])
    if "oneOf" in schema:
        return " | ".join(_schema_label(item) for item in schema.get("oneOf") or [])
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        return " | ".join(str(item) for item in schema_type)
    if schema_type == "array":
        return f"{_schema_label(schema.get('items'))}[]"
    if schema_type:
        return str(schema_type)
    if "properties" in schema:
        return "object"
    return "any"


def _request_example(operation: dict[str, Any], spec: dict[str, Any],
                     metadata: dict[str, Any]) -> tuple[str | None, Any, str | None]:
    op_id = operation["operationId"]
    override = (metadata.get("examples") or {}).get(op_id) or {}
    if "request" in override:
        return "application/json", override["request"], None
    body = operation.get("requestBody")
    if not isinstance(body, dict):
        return None, None, None
    content = body.get("content") or {}
    if not isinstance(content, dict) or not content:
        return None, None, None
    content_type = "application/json" if "application/json" in content else sorted(content)[0]
    media = content.get(content_type) or {}
    schema = media.get("schema") if isinstance(media, dict) else None
    example = example_for_schema(schema, spec) if isinstance(schema, dict) else None
    if example is None and isinstance(schema, dict) and not schema:
        example = {}
    return content_type, example, _schema_label(schema) if schema is not None else None


def _success_response(operation: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    responses = operation.get("responses") or {}
    candidates: list[tuple[int, str, dict[str, Any]]] = []
    for status, response in responses.items():
        try:
            numeric = int(str(status))
        except (TypeError, ValueError):
            continue
        if 200 <= numeric < 300 and isinstance(response, dict):
            candidates.append((numeric, str(status), response))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    _, status, response = candidates[0]
    return status, response


def _response_example(operation: dict[str, Any], spec: dict[str, Any],
                      metadata: dict[str, Any]) -> tuple[str | None, str | None, Any, str | None]:
    op_id = operation["operationId"]
    override = (metadata.get("examples") or {}).get(op_id) or {}
    if "response" in override:
        success = _success_response(operation)
        status = success[0] if success else "200"
        content_type = None
        schema_label = None
        if success and isinstance(success[1].get("content"), dict):
            content = success[1]["content"]
            if content:
                content_type = "application/json" if "application/json" in content else sorted(content)[0]
                media = content.get(content_type) or {}
                if isinstance(media, dict):
                    schema = media.get("schema")
                    if isinstance(schema, dict):
                        schema_label = _schema_label(schema)
        return status, content_type, override["response"], schema_label
    success = _success_response(operation)
    if success is None:
        return None, None, None, None
    status, response = success
    content = response.get("content")
    if not isinstance(content, dict) or not content:
        return status, None, None, None
    content_type = "application/json" if "application/json" in content else sorted(content)[0]
    media = content.get(content_type) or {}
    if not isinstance(media, dict):
        return status, content_type, None, None
    schema = media.get("schema")
    label = _schema_label(schema) if schema is not None else None
    if content_type == "application/json":
        example = example_for_schema(schema, spec) if isinstance(schema, dict) else None
    elif content_type.startswith("text/"):
        example = "text response"
    elif content_type == "text/event-stream":
        example = "event-stream (SSE)"
    elif content_type in ("application/octet-stream", "application/zip") \
            or content_type.startswith("application/"):
        example = "<binary>"
    else:
        example = None
    return status, content_type, example, label


def _error_rows(operation: dict[str, Any], metadata: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    errors_meta = metadata.get("errors") or {}
    responses = operation.get("responses") or {}
    for status, response in responses.items():
        status_text = str(status)
        if status_text.startswith("2"):
            continue
        if not isinstance(response, dict):
            response = {}
        content = response.get("content") or {}
        schema_label = ""
        if isinstance(content, dict) and "application/json" in content:
            media = content.get("application/json") or {}
            if isinstance(media, dict):
                schema_label = _schema_label(media.get("schema"))
        description = str(
            errors_meta.get(status_text)
            or response.get("description")
            or ""
        )
        rows.append({
            "status": status_text,
            "schema": schema_label or "-",
            "description": description,
        })
    rows.sort(key=lambda row: (not row["status"].isdigit(), row["status"]))
    return rows


# ---- markdown rendering ---------------------------------------------------


def _cell(text: Any) -> str:
    value = str(text if text is not None else "")
    value = value.replace("|", "\\|").replace("\n", " ").strip()
    return value or "-"


def _json_block(value: Any) -> list[str]:
    payload = json.dumps(value, ensure_ascii=False, indent=2)
    return ["```json", payload, "```"]


def _render_state_transitions(entries: Iterable[dict[str, Any]],
                              vocab: dict[str, tuple[str, ...]]) -> list[str]:
    lines: list[str] = []
    for entry in entries:
        states = vocab.get(str(entry.get("vocab")), ())
        lines.append(f"### {entry.get('entity')}")
        lines.append("")
        if entry.get("description"):
            lines.append(str(entry["description"]))
            lines.append("")
        lines.append(f"- Vocabulary: `{entry.get('vocab')}`")
        if states:
            lines.append("- States: " + ", ".join(f"`{state}`" for state in states))
        lines.append("")
        lines.append("| From | To | Trigger |")
        lines.append("|---|---|---|")
        for step in entry.get("transitions") or []:
            lines.append(
                f"| `{_cell(step.get('from'))}` | `{_cell(step.get('to'))}` "
                f"| {_cell(step.get('trigger'))} |"
            )
        lines.append("")
    return lines


def _render_operation(operation: dict[str, Any], spec: dict[str, Any],
                      metadata: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    method_path = f"{operation['method'].upper()} {operation['path']}"
    summary = operation["summary"] or operation["operationId"]
    lines.append(f"### `{method_path}` — {summary}")
    lines.append("")
    lines.append(f"- Operation ID: `{operation['operationId']}`")
    lines.append(f"- Tags: {', '.join(f'`{tag}`' for tag in operation['tags'])}")
    idem_label, idem_description = idempotency_for(operation, metadata)
    lines.append(f"- **Idempotency**: **{idem_label}** — {idem_description}")
    if operation["description"]:
        lines.append("")
        lines.append(operation["description"])
    lines.append("")

    params = _visible_parameters(operation)
    lines.append("#### Parameters")
    lines.append("")
    if params:
        lines.append("| Name | In | Required | Type | Description |")
        lines.append("|---|---|---|---|---|")
        for param in params:
            schema = param.get("schema") if isinstance(param, dict) else None
            lines.append(
                f"| `{_cell(param.get('name'))}` | {_cell(param.get('in'))} "
                f"| {'yes' if param.get('required') else 'no'} "
                f"| `{_cell(_schema_label(schema))}` "
                f"| {_cell(param.get('description'))} |"
            )
    else:
        lines.append("No endpoint-specific parameters (global auth headers apply).")
    lines.append("")

    lines.append("#### Request")
    lines.append("")
    body = operation.get("requestBody")
    request_type, request_example, request_schema_label = _request_example(
        operation, spec, metadata)
    if isinstance(body, dict):
        required = "required" if body.get("required") else "optional"
        lines.append(
            f"Request body: **{required}**, content type `{request_type or 'application/json'}`"
            + (f", schema `{request_schema_label}`" if request_schema_label else "")
        )
    else:
        lines.append("No request body.")
    if request_example is not None:
        lines.append("")
        lines.append("**Request example**")
        lines.append("")
        lines.extend(_json_block(request_example))
    elif isinstance(body, dict):
        lines.append("")
        lines.append("**Request example**: none (no body schema).")
    lines.append("")

    lines.append("#### Response")
    lines.append("")
    status, content_type, response_example, response_schema_label = _response_example(
        operation, spec, metadata)
    if status is None:
        lines.append("No documented success response.")
    else:
        lines.append(
            f"Success status: `{status}`"
            + (f", content type `{content_type}`" if content_type else "")
            + (f", schema `{response_schema_label}`" if response_schema_label else "")
        )
        if response_example is not None:
            lines.append("")
            lines.append("**Response example**")
            lines.append("")
            lines.extend(_json_block(response_example))
    lines.append("")

    lines.append("#### Errors")
    lines.append("")
    error_rows = _error_rows(operation, metadata)
    if error_rows:
        lines.append("| Status | Schema | Description |")
        lines.append("|---|---|---|")
        for row in error_rows:
            lines.append(
                f"| `{row['status']}` | `{_cell(row['schema'])}` "
                f"| {_cell(row['description'])} |"
            )
    else:
        lines.append("No documented error responses.")
    lines.append("")
    return lines


def _render_index(spec: dict[str, Any], metadata: dict[str, Any],
                  operations: list[dict[str, Any]], tags: list[str],
                  vocab: dict[str, tuple[str, ...]]) -> str:
    info = spec.get("info") or {}
    counts = {tag: 0 for tag in tags}
    for operation in operations:
        for tag in operation["tags"]:
            counts[tag] = counts.get(tag, 0) + 1
    lines: list[str] = [
        _HEADER.rstrip("\n"),
        "",
        "# Anvil API Reference",
        "",
        "> Generated from the live FastAPI OpenAPI document. Do not edit by hand.",
        ">",
        f"> OpenAPI `{spec.get('openapi', '')}` · `{info.get('title', '')}` "
        f"`{info.get('version', '')}` · "
        f"{len(operations)} operations / {len(spec.get('paths') or {})} paths / "
        f"{len(tags)} tags.",
        "",
        "Related generated docs: "
        "[Architecture](ARCHITECTURE.md) · [Modules](MODULES.md) · "
        "[Configuration](CONFIG.md)",
        "",
        "## Authentication",
        "",
        "All `/api/v1` endpoints accept the human session header "
        "`X-Anvil-Session` and optional role override `X-Anvil-Role`. "
        "Agent calls use a role-scoped session token and are rejected with `403` "
        "on human-only endpoints. These headers are documented globally rather "
        "than repeated on every operation.",
        "",
        "## Tags",
        "",
        "| Tag | Title | Operations | Reference |",
        "|---|---|---:|---|",
    ]
    for tag in tags:
        entry = (metadata.get("tags") or {}).get(tag) or {}
        title = entry.get("title") or tag
        lines.append(
            f"| `{tag}` | {_cell(title)} | {counts.get(tag, 0)} "
            f"| [api/{tag_filename(tag)}](api/{tag_filename(tag)}) |"
        )
    lines.append("")

    lines.extend([
        "## Error Schema",
        "",
        "Non-2xx JSON responses use the unified error envelope (#486). "
        "The legacy `detail` payload is preserved and an `error` object is added:",
        "",
        "- `error.code`: stable category (`bad_request`, `unauthorized`, "
        "`forbidden`, `not_found`, `conflict`, `validation_error`, "
        "`rate_limited`, `service_unavailable`)",
        "- `error.message` / `error.action`: human-readable reason and "
        "actionable next step",
        "- `error.details` / `error.domain_code`: structured details when the "
        "legacy `detail` is an object (e.g. evidence/claim facts)",
        "- `HTTPException` errors: `{\"detail\": \"<message>\", \"error\": {...}}`",
        "- structured errors: `{\"detail\": {\"code\": \"...\", \"message\": \"...\"}, \"error\": {...}}`",
        "- request validation errors (`422`): `{\"detail\": [ValidationError, ...], \"error\": {...}}`",
        "",
        "### Status codes",
        "",
        "| Status | Meaning |",
        "|---|---|",
    ])
    for status, description in sorted(
            (metadata.get("errors") or {}).items(),
            key=lambda item: (not str(item[0]).isdigit(), str(item[0]))):
        lines.append(f"| `{status}` | {_cell(description)} |")
    lines.append("")
    lines.append("### Error examples")
    lines.append("")
    for example in metadata.get("error_examples") or []:
        lines.append(f"**{example.get('title')}** (`{example.get('status')}`)")
        lines.append("")
        lines.extend(_json_block(example.get("body")))
        lines.append("")
    schemas = (spec.get("components") or {}).get("schemas") or {}
    error_schemas = {
        name: schema for name, schema in sorted(schemas.items())
        if "Error" in name or "ValidationError" in name
    }
    if error_schemas:
        lines.append("### Error component schemas")
        lines.append("")
        for name, schema in error_schemas.items():
            lines.append(f"#### `{name}`")
            lines.append("")
            lines.extend(_json_block(schema))
            lines.append("")

    lines.extend([
        "## State Transitions",
        "",
        "State vocabularies come from `anvil/status_vocab.py`; each tag page "
        "repeats the entities relevant to that tag.",
        "",
    ])
    lines.extend(_render_state_transitions(
        metadata.get("state_transitions") or [], vocab))

    lines.extend([
        "## Generated build checks",
        "",
        "```bash",
        "cd dev",
        ".venv/bin/python scripts/gen_api_docs.py --check",
        ".venv/bin/python scripts/check_openapi_breaking.py",
        ".venv/bin/python scripts/gen_api_client.py --check",
        "```",
        "",
    ])
    return "\n".join(lines)


def _render_tag_page(tag: str, spec: dict[str, Any], metadata: dict[str, Any],
                     operations: list[dict[str, Any]],
                     vocab: dict[str, tuple[str, ...]]) -> str:
    entry = (metadata.get("tags") or {}).get(tag) or {}
    title = entry.get("title") or tag
    description = entry.get("description") or ""
    tag_ops = [op for op in operations if tag in op["tags"]]
    lines: list[str] = [
        _HEADER.rstrip("\n"),
        "",
        f"# {title} (`{tag}`)",
        "",
        "[← API reference index](../api-reference.md)",
        "",
        description,
        "",
        f"- Operations: {len(tag_ops)}",
        "",
    ]
    transitions = [
        item for item in (metadata.get("state_transitions") or [])
        if tag in (item.get("tags") or [])
    ]
    if transitions:
        lines.extend(["## State transitions", ""])
        lines.extend(_render_state_transitions(transitions, vocab))

    lines.extend(["## Operations", ""])
    for operation in tag_ops:
        lines.extend(_render_operation(operation, spec, metadata))
    return "\n".join(lines)


def render_documents(spec: dict[str, Any], metadata: dict[str, Any]) -> dict[str, str]:
    """Return ``{repo-relative path: markdown}`` for the index and all tags."""
    operations = spec_operations(spec)
    tags = spec_tags(spec)
    vocab = _vocab_table()
    documents: dict[str, str] = {
        INDEX_REL: _render_index(spec, metadata, operations, tags, vocab),
    }
    for tag in tags:
        documents[f"{API_DIR_REL}/{tag_filename(tag)}"] = _render_tag_page(
            tag, spec, metadata, operations, vocab)
    return documents


def write_documents(documents: dict[str, str], root: Path | str = ROOT) -> list[Path]:
    base = Path(root)
    written: list[Path] = []
    for rel, content in sorted(documents.items()):
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.rstrip("\n") + "\n", encoding="utf-8")
        written.append(target)
    return written


def check_documents(documents: dict[str, str], root: Path | str = ROOT) -> list[str]:
    base = Path(root)
    problems: list[str] = []
    expected = set(documents)
    for rel, content in sorted(documents.items()):
        target = base / rel
        if not target.exists():
            problems.append(f"missing generated doc: {rel}")
            continue
        actual = target.read_text(encoding="utf-8")
        if actual != content.rstrip("\n") + "\n":
            problems.append(f"generated doc drift: {rel} (stale; {GENERATE_HINT})")
    api_dir = base / API_DIR_REL
    if api_dir.exists():
        for path in sorted(api_dir.glob("*.md")):
            rel = path.relative_to(base).as_posix()
            if rel not in expected:
                problems.append(f"stale generated doc: {rel} (remove or regenerate; {GENERATE_HINT})")
    return problems
