"""Ticket #486: typed request models replacing untyped bodies stay additive.

The OpenAPI gate resolves ``$ref`` before classifying request/response shapes,
so replacing ``{type: object, additionalProperties: true}`` with a typed
component whose fields are optional and still allow extra keys is additive;
removing the extra-key allowance or adding required fields remains breaking.
"""
from __future__ import annotations

from scripts import openapi_compat as compat


def _spec(body_schema, *, model_schema=None):
    schemas = {"BodyIn": model_schema} if model_schema is not None else {}
    return {
        "openapi": "3.1.0",
        "info": {"title": "Demo", "version": "1.0.0"},
        "paths": {
            "/api/v1/items": {
                "post": {
                    "operationId": "create_item",
                    "tags": ["items"],
                    "responses": {"200": {"description": "OK"}},
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": body_schema}},
                    },
                },
            },
        },
        "components": {"schemas": schemas},
    }


def test_untyped_object_to_optional_extra_allow_model_is_additive():
    old = _spec({"type": "object", "additionalProperties": True, "title": "Body"})
    new = _spec({"$ref": "#/components/schemas/BodyIn"}, model_schema={
        "type": "object",
        "properties": {"roles": {"anyOf": [
            {"type": "array", "items": {"type": "string"}}, {"type": "null"}]}},
        "additionalProperties": True,
        "title": "BodyIn",
    })
    changes = compat.classify_spec_changes(old, new)
    assert {c.severity for c in changes} == {"additive"}, [
        (c.severity, c.code, c.detail) for c in changes]


def test_typed_request_required_field_and_closed_object_remain_breaking():
    old = _spec({"$ref": "#/components/schemas/BodyIn"}, model_schema={
        "type": "object",
        "properties": {"roles": {"type": "array", "items": {"type": "string"}}},
        "additionalProperties": True,
        "title": "BodyIn",
    })
    new = _spec({"$ref": "#/components/schemas/BodyIn"}, model_schema={
        "type": "object",
        "properties": {"roles": {"type": "array", "items": {"type": "string"}}},
        "required": ["roles"],
        "additionalProperties": False,
        "title": "BodyIn",
    })
    breaking = {c.code for c in compat.classify_spec_changes(old, new)
                if c.severity == "breaking"}
    assert "property_became_required" in breaking
    assert "additional_properties_removed" in breaking
