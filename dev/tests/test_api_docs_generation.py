"""Ticket #485: generated tag-grouped API reference and frontend client."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import api_docs
from scripts import openapi_compat as compat

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent


@pytest.fixture(scope="module")
def live_spec():
    return compat.build_current_spec()


def _mini_spec():
    return {
        "openapi": "3.1.0",
        "info": {"title": "Mini", "version": "1.0.0"},
        "paths": {
            "/api/v1/things/{thing_id}": {
                "get": {
                    "tags": ["things"],
                    "summary": "Get Thing",
                    "description": "Read one thing.",
                    "operationId": "get_thing_api_v1_things__thing_id__get",
                    "parameters": [
                        {"name": "thing_id", "in": "path", "required": True,
                         "schema": {"type": "string"}},
                        {"name": "X-Anvil-Session", "in": "header",
                         "required": False, "schema": {"type": "string"}},
                    ],
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/ThingOut"}}},
                        },
                        "404": {
                            "description": "Not Found",
                            "content": {"application/json": {"schema": {
                                "type": "object", "properties": {
                                    "detail": {"type": "string"}}}}},
                        },
                        "422": {
                            "description": "Validation Error",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/HTTPValidationError"}}},
                        },
                    },
                },
                "post": {
                    "tags": ["things"],
                    "summary": "Create Thing",
                    "description": "Create a thing (not idempotent).",
                    "operationId": "create_thing_api_v1_things_post",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "$ref": "#/components/schemas/ThingIn"}}},
                    },
                    "responses": {
                        "201": {
                            "description": "Created",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/ThingOut"}}},
                        },
                    },
                },
            },
        },
        "components": {"schemas": {
            "ThingIn": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "count": {"type": "integer"},
                },
                "required": ["name"],
            },
            "ThingOut": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "state": {"type": "string", "enum": ["open", "done"]},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "state"],
            },
            "HTTPValidationError": {
                "type": "object",
                "properties": {"detail": {"type": "array", "items": {
                    "type": "object"}}},
            },
        }},
    }


def _mini_metadata():
    return {
        "version": 1,
        "tags": {
            "things": {"title": "Things", "description": "Thing endpoints."},
        },
        "state_transitions": [{
            "entity": "thing",
            "vocab": "TASK_STATUSES",
            "tags": ["things"],
            "description": "Thing status example.",
            "transitions": [{"from": "todo", "to": "in_progress",
                             "trigger": "start"}],
        }],
        "idempotency": {
            "create_thing_api_v1_things_post": {
                "kind": "keyed",
                "description": "Send Idempotency-Key to dedupe creates.",
            },
        },
        "examples": {
            "create_thing_api_v1_things_post": {
                "request": {"name": "demo", "count": 2},
            },
        },
        "errors": {"404": "Not found.", "422": "Validation failed."},
        "error_examples": [{
            "title": "Not found", "status": 404,
            "body": {"detail": "thing not found"},
        }],
    }


def test_metadata_validation_catches_missing_and_stale_entries():
    spec = _mini_spec()
    metadata = _mini_metadata()
    assert api_docs.validate_metadata(spec, metadata) == []

    metadata["tags"]["stale"] = {"title": "Stale", "description": "gone"}
    metadata["tags"].pop("things")
    metadata["idempotency"]["missing_op"] = {"kind": "keyed", "description": "x"}
    metadata["state_transitions"][0]["transitions"].append(
        {"from": "todo", "to": "not_a_state", "trigger": "x"})
    problems = api_docs.validate_metadata(spec, metadata)
    joined = "\n".join(problems)
    assert "missing tag metadata" in joined
    assert "stale tag metadata" in joined
    assert "missing_op" in joined
    assert "not_a_state" in joined


def test_example_generator_resolves_refs_enums_arrays_and_cycles():
    spec = _mini_spec()
    examples = api_docs.example_for_schema(
        {"$ref": "#/components/schemas/ThingOut"}, spec)
    assert examples["id"] == "item-1"
    assert examples["state"] == "open"
    assert examples["tags"] == ["string"]

    request = api_docs.example_for_schema(
        {"$ref": "#/components/schemas/ThingIn"}, spec)
    assert request["name"] == "Example"
    assert "count" in request

    # Self-referential schema must terminate deterministically.
    cyclic = {
        "components": {"schemas": {
            "Node": {"type": "object", "properties": {
                "value": {"type": "string"},
                "child": {"$ref": "#/components/schemas/Node"},
            }, "required": ["value"]},
        }},
        "paths": {},
    }
    node = api_docs.example_for_schema(
        {"$ref": "#/components/schemas/Node"}, cyclic)
    assert node["value"] == "string"


def test_render_documents_groups_by_tag_with_examples_and_contract_sections():
    spec = _mini_spec()
    metadata = _mini_metadata()
    docs = api_docs.render_documents(spec, metadata)
    assert "docs/api-reference.md" in docs
    assert "docs/api/things.md" in docs

    index = docs["docs/api-reference.md"]
    assert "AUTO-GENERATED" in index
    assert "Error Schema" in index
    assert "State Transitions" in index
    assert "Things" in index
    assert "HTTPValidationError" in index
    assert "thing not found" in index

    page = docs["docs/api/things.md"]
    assert "GET /api/v1/things/{thing_id}" in page
    assert "POST /api/v1/things" in page
    assert "Request example" in page
    assert "Response example" in page
    assert '"name": "demo"' in page
    assert '"state": "open"' in page
    assert "Idempotency" in page
    assert "Send Idempotency-Key to dedupe creates." in page
    assert "State transitions" in page
    assert "todo" in page and "in_progress" in page
    assert "Errors" in page
    assert "404" in page
    # Auth headers are documented globally instead of repeated per operation.
    assert "X-Anvil-Session" in index
    assert "X-Anvil-Session" not in page


def test_render_documents_has_valid_json_blocks():
    docs = api_docs.render_documents(_mini_spec(), _mini_metadata())
    page = docs["docs/api/things.md"]
    blocks = page.split("```json")[1:]
    assert blocks
    for block in blocks:
        raw = block.split("```", 1)[0]
        json.loads(raw)


def test_write_and_check_documents_detects_drift(tmp_path):
    docs = api_docs.render_documents(_mini_spec(), _mini_metadata())
    assert api_docs.check_documents(docs, tmp_path) != []  # missing files
    api_docs.write_documents(docs, tmp_path)
    assert api_docs.check_documents(docs, tmp_path) == []

    path = tmp_path / "docs/api/things.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nmanual edit\n",
                    encoding="utf-8")
    problems = api_docs.check_documents(docs, tmp_path)
    assert any("drift" in p or "stale" in p for p in problems)

    # Extra generated page is flagged too.
    api_docs.write_documents(docs, tmp_path)
    extra = tmp_path / "docs/api/extra.md"
    extra.write_text("stale", encoding="utf-8")
    assert any("docs/api/extra.md" in p for p in api_docs.check_documents(docs, tmp_path))


def test_live_metadata_is_valid_and_docs_are_in_sync(live_spec):
    metadata = api_docs.load_metadata()
    problems = api_docs.validate_metadata(live_spec, metadata)
    assert problems == [], "\n".join(problems)

    documents = api_docs.render_documents(live_spec, metadata)
    # Every OpenAPI tag gets a page and the index links all of them.
    tags = api_docs.spec_tags(live_spec)
    assert tags
    for tag in tags:
        assert f"docs/api/{api_docs.tag_filename(tag)}" in documents
    index = documents["docs/api-reference.md"]
    assert "tags" in index.lower()
    assert "Request example" in documents[f"docs/api/{api_docs.tag_filename(tags[0])}"]

    assert api_docs.check_documents(documents, ROOT) == [], (
        "generated API docs drifted; run dev/.venv/bin/python "
        "dev/scripts/gen_api_docs.py"
    )


# ---- generated frontend client -------------------------------------------


def test_generated_client_renders_typed_operations_and_runtime_helper():
    from scripts import gen_api_client

    text = gen_api_client.render_generated_client(_mini_spec())
    assert "AUTO-GENERATED" in text
    assert "export type ApiOperationId" in text
    assert "get_thing_api_v1_things__thing_id__get" in text
    assert "create_thing_api_v1_things_post" in text
    assert "export const API_OPERATIONS" in text
    assert "export interface OperationRequestBodies" in text
    assert "export interface OperationResponses" in text
    assert 'components["schemas"]["ThingOut"]' in text
    assert "export function createGeneratedClient" in text
    assert "encodeURIComponent" in text


def test_generated_client_is_in_sync_with_spec(tmp_path):
    from scripts import gen_api_client

    spec = _mini_spec()
    text = gen_api_client.render_generated_client(spec)
    expected = tmp_path / "client.ts"
    expected.write_text(text, encoding="utf-8")
    assert gen_api_client.check_generated_client(spec, expected) == []

    expected.write_text(text + "\n// drift\n", encoding="utf-8")
    problems = gen_api_client.check_generated_client(spec, expected)
    assert problems


def test_checked_in_generated_client_is_in_sync(live_spec):
    from scripts import gen_api_client

    target = gen_api_client.CLIENT_PATH
    assert target.exists(), "run dev/.venv/bin/python dev/scripts/gen_api_client.py"
    assert gen_api_client.check_generated_client(live_spec, target) == []
    text = target.read_text(encoding="utf-8")
    assert "docs/api-reference.md" not in text
    assert "createGeneratedClient" in text
