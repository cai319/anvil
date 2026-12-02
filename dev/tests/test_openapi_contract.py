"""Ticket #172: every JSON success response has an explicit response model.

Before #172 the API left 290 of 393 success responses undocumented, so the
generated TypeScript saw ``unknown`` for most reads. These tests pin the fix:

- no ``application/json`` 2xx response may have an empty schema;
- the response-model registry contains no stale endpoint names;
- representative reads resolve to their named component;
- stream/file endpoints document their real media type instead of a bogus
  ``application/json`` blob.
"""
from __future__ import annotations

from anvil import api_models

API = "/api/v1"
_METHODS = ("get", "post", "put", "patch", "delete")


def _walk_routes(routes):
    for route in routes:
        endpoint = getattr(route, "endpoint", None)
        if endpoint is not None:
            yield route
            continue
        nested = getattr(route, "original_router", None)
        if nested is not None:
            yield from _walk_routes(getattr(nested, "routes", []))
            continue
        if hasattr(route, "routes"):
            yield from _walk_routes(route.routes)


def _json_success_schemas(spec):
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if method not in _METHODS:
                continue
            for code, response in operation.get("responses", {}).items():
                if not str(code).startswith("2"):
                    continue
                content = response.get("content", {})
                if "application/json" not in content:
                    continue
                yield path, method, code, content["application/json"].get("schema")


def _ref_name(schema) -> str | None:
    ref = (schema or {}).get("$ref")
    return ref.rsplit("/", 1)[-1] if ref else None


def test_every_json_success_response_is_typed(app):
    spec = app.openapi()
    untyped = [
        (method.upper(), code, path)
        for path, method, code, schema in _json_success_schemas(spec)
        if not schema or schema == {}
    ]
    assert untyped == [], f"untyped JSON success responses: {untyped}"


def test_json_success_response_count_is_large(app):
    # Regression floor: #172 typed the previously undocumented surface. A drop
    # here means routes lost their documented schema.
    schemas = list(_json_success_schemas(app.openapi()))
    assert len(schemas) >= 360


def test_response_model_registry_has_no_stale_endpoint_names(app):
    used = {
        f"{route.endpoint.__module__}.{route.endpoint.__name__}"
        for route in _walk_routes(app.routes)
    }
    stale = sorted(set(api_models.RESPONSE_MODELS) - used)
    assert stale == [], f"response models registered for missing endpoints: {stale}"


def test_representative_reads_resolve_to_named_components(app):
    spec = app.openapi()

    def response_schema(path, method, code="200"):
        return spec["paths"][path][method]["responses"][code]["content"][
            "application/json"]["schema"]

    assert _ref_name(response_schema(f"{API}/inbox", "get")) == "InboxOut"
    assert _ref_name(response_schema(
        f"{API}/tasks/{{tid}}/clarification", "get")) == "ClarificationStateOut"
    assert _ref_name(response_schema(
        f"{API}/tasks/{{tid}}/deliverables", "get")) == "TaskDeliverablesOut"
    assert _ref_name(response_schema(
        f"{API}/workflows/{{wid}}/steps/{{sid}}/packet", "get")) == "StepPacketOut"
    assert _ref_name(response_schema(f"{API}/events/stats", "get")) == "EventsStatsOut"

    jobs = response_schema(f"{API}/check-jobs", "get")
    assert jobs["type"] == "array"
    assert _ref_name(jobs["items"]) == "SandboxJobOut"


def test_stream_and_file_endpoints_document_real_media_types(app):
    spec = app.openapi()

    events = spec["paths"][f"{API}/events"]["get"]["responses"]["200"]["content"]
    assert "text/event-stream" in events
    assert "application/json" not in events

    replay = spec["paths"][f"{API}/tasks/{{tid}}/replay/log"]["get"][
        "responses"]["200"]["content"]
    assert "text/plain" in replay
    assert "application/json" not in replay
