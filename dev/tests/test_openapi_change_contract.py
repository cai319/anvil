"""Ticket #485: OpenAPI changes are classified additive vs breaking.

The breaking gate compares the generated OpenAPI document against the committed
baseline (or a base git ref in CI). Additive changes pass; breaking changes
fail unless an explicit approval entry (ticket + reason) matches the change
fingerprint.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import openapi_compat as compat

DEV = Path(__file__).resolve().parents[1]
ROOT = DEV.parent


def _op(path: str, method: str, *, parameters=None, request_schema=None,
        responses=None, required_body=True, summary="", description=""):
    operation = {
        "operationId": f"{method}_{path.strip('/').replace('/', '_').replace('{', '').replace('}', '')}",
        "tags": ["demo"],
        "summary": summary,
        "description": description,
        "parameters": parameters or [],
        "responses": responses or {
            "200": {
                "description": "OK",
                "content": {"application/json": {
                    "schema": {"type": "object", "properties": {
                        "id": {"type": "string"},
                    }, "required": ["id"]}}},
            },
        },
    }
    if request_schema is not None:
        operation["requestBody"] = {
            "required": required_body,
            "content": {"application/json": {"schema": request_schema}},
        }
    return operation


def _spec(paths=None, schemas=None):
    return {
        "openapi": "3.1.0",
        "info": {"title": "Demo", "version": "1.0.0"},
        "paths": paths or {},
        "components": {"schemas": schemas or {}},
    }


def _json_response(schema, status="200"):
    return {
        status: {
            "description": "OK",
            "content": {"application/json": {"schema": schema}},
        }
    }


def test_identical_specs_have_no_changes():
    spec = _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}})
    assert compat.classify_spec_changes(spec, spec) == []


def test_metadata_only_change_is_not_breaking():
    old = _spec({"/api/v1/items": {"get": _op(
        "/api/v1/items", "get", summary="Old", description="old docs")}})
    new = _spec({"/api/v1/items": {"get": _op(
        "/api/v1/items", "get", summary="New", description="new docs")}})
    assert compat.classify_spec_changes(old, new) == []


def test_new_route_is_additive():
    old = _spec()
    new = _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}})
    changes = compat.classify_spec_changes(old, new)
    assert [c.severity for c in changes] == ["additive"]
    assert changes[0].code == "operation_added"


def test_additive_response_field_and_enum_value_are_additive():
    old = _spec(
        {"/api/v1/items": {"get": _op("/api/v1/items", "get", responses=_json_response({
            "type": "object",
            "properties": {"state": {"type": "string", "enum": ["a", "b"]}},
            "required": ["state"],
        }))}},
    )
    new = _spec(
        {"/api/v1/items": {"get": _op("/api/v1/items", "get", responses=_json_response({
            "type": "object",
            "properties": {
                "state": {"type": "string", "enum": ["a", "b", "c"]},
                "extra": {"type": "string"},
            },
            "required": ["state"],
        }))}},
    )
    changes = compat.classify_spec_changes(old, new)
    assert changes
    assert {c.severity for c in changes} == {"additive"}
    assert {c.code for c in changes} >= {"property_added", "enum_value_added"}


def test_new_optional_request_field_and_parameter_are_additive():
    old = _spec({"/api/v1/items": {"post": _op(
        "/api/v1/items", "post",
        parameters=[{"name": "q", "in": "query", "required": False,
                     "schema": {"type": "string"}}],
        request_schema={"type": "object", "properties": {
            "name": {"type": "string"}}, "required": ["name"]},
    )}})
    new = _spec({"/api/v1/items": {"post": _op(
        "/api/v1/items", "post",
        parameters=[
            {"name": "q", "in": "query", "required": False,
             "schema": {"type": "string"}},
            {"name": "limit", "in": "query", "required": False,
             "schema": {"type": "integer"}},
        ],
        request_schema={"type": "object", "properties": {
            "name": {"type": "string"},
            "note": {"type": "string"},
        }, "required": ["name"]},
    )}})
    changes = compat.classify_spec_changes(old, new)
    assert changes
    assert {c.severity for c in changes} == {"additive"}


@pytest.mark.parametrize(
    ("old_spec", "new_spec", "expected_code"),
    [
        pytest.param(
            _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}}),
            _spec(),
            "operation_removed",
            id="removed-operation",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}}),
            _spec({"/api/v1/items": {"post": _op("/api/v1/items", "post")}}),
            "operation_removed",
            id="removed-method",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "object", "properties": {
                    "id": {"type": "string"}, "name": {"type": "string"}},
                    "required": ["id"]}))}}),
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "object", "properties": {
                    "id": {"type": "string"}},
                    "required": ["id"]}))}}),
            "property_removed",
            id="removed-response-property",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"post": _op(
                "/api/v1/items", "post",
                request_schema={"type": "object", "properties": {
                    "name": {"type": "string"}}, "required": []})}}),
            _spec({"/api/v1/items": {"post": _op(
                "/api/v1/items", "post",
                request_schema={"type": "object", "properties": {
                    "name": {"type": "string"},
                    "count": {"type": "integer"}},
                    "required": ["count"]})}}),
            "required_property_added",
            id="new-required-request-property",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"post": _op(
                "/api/v1/items", "post",
                request_schema={"type": "object", "properties": {
                    "name": {"type": "string"}}, "required": []})}}),
            _spec({"/api/v1/items": {"post": _op(
                "/api/v1/items", "post",
                request_schema={"type": "object", "properties": {
                    "name": {"type": "string"}},
                    "required": ["name"]})}}),
            "property_became_required",
            id="request-property-became-required",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "object", "properties": {
                    "id": {"type": "string"}}, "required": ["id"]}))}}),
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "object", "properties": {
                    "id": {"type": "integer"}}, "required": ["id"]}))}}),
            "schema_type_changed",
            id="property-type-changed",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "string", "enum": ["a", "b"]}))}}),
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "string", "enum": ["a"]}))}}),
            "enum_value_removed",
            id="enum-value-removed",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "object", "properties": {
                    "id": {"type": "string"}}, "required": ["id"]}))}}),
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "object", "properties": {
                    "id": {"type": "string"}}, "required": []}))}}),
            "response_property_became_optional",
            id="response-property-became-optional",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                parameters=[{"name": "q", "in": "query", "required": False,
                             "schema": {"type": "string"}}])}}),
            _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}}),
            "parameter_removed",
            id="removed-parameter",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}}),
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                parameters=[{"name": "q", "in": "query", "required": True,
                             "schema": {"type": "string"}}])}}),
            "required_parameter_added",
            id="new-required-parameter",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses=_json_response({"type": "string"}))}}),
            _spec({"/api/v1/items": {"get": _op(
                "/api/v1/items", "get",
                responses={"204": {"description": "No Content"}})}}),
            "response_removed",
            id="removed-response-status",
        ),
        pytest.param(
            _spec({"/api/v1/items": {"post": _op(
                "/api/v1/items", "post",
                request_schema={"type": "object", "properties": {
                    "name": {"type": "string"}}, "required": []})}}),
            _spec({"/api/v1/items": {"post": _op(
                "/api/v1/items", "post",
                request_schema={"type": "object", "properties": {
                    "name": {"type": "integer"}}, "required": []})}}),
            "schema_type_changed",
            id="request-property-type-changed",
        ),
    ],
)
def test_breaking_changes_are_classified(old_spec, new_spec, expected_code):
    changes = compat.classify_spec_changes(old_spec, new_spec)
    breaking = [c for c in changes if c.severity == "breaking"]
    assert breaking
    assert expected_code in {c.code for c in breaking}


def test_referenced_component_schema_change_is_classified():
    old = _spec(
        {"/api/v1/items": {"get": _op(
            "/api/v1/items", "get",
            responses=_json_response({"$ref": "#/components/schemas/ItemOut"}))}},
        schemas={"ItemOut": {"type": "object", "properties": {
            "id": {"type": "string"}, "name": {"type": "string"}},
            "required": ["id", "name"]}},
    )
    new = _spec(
        {"/api/v1/items": {"get": _op(
            "/api/v1/items", "get",
            responses=_json_response({"$ref": "#/components/schemas/ItemOut"}))}},
        schemas={"ItemOut": {"type": "object", "properties": {
            "id": {"type": "string"}},
            "required": ["id"]}},
    )
    changes = compat.classify_spec_changes(old, new)
    breaking = [c for c in changes if c.severity == "breaking"]
    assert any(c.code == "property_removed" for c in breaking)


def test_approval_gate_blocks_unapproved_breaking_and_allows_approved(tmp_path):
    old = _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}})
    new = _spec()
    changes = compat.classify_spec_changes(old, new)
    breaking = [c for c in changes if c.severity == "breaking"]
    assert len(breaking) == 1

    unapproved = compat.evaluate_changes(changes, {"version": 1, "approved": []})
    assert unapproved["ok"] is False
    assert len(unapproved["unapproved_breaking"]) == 1

    approvals = {
        "version": 1,
        "approved": [{
            "fingerprint": breaking[0].fingerprint,
            "ticket": "#485",
            "reason": "route retired by design",
            "code": breaking[0].code,
            "location": breaking[0].location,
        }],
    }
    assert compat.validate_approvals(approvals) == []
    approved = compat.evaluate_changes(changes, approvals)
    assert approved["ok"] is True
    assert approved["unapproved_breaking"] == []
    assert len(approved["approved_breaking"]) == 1


def test_approval_requires_ticket_and_reason():
    bad = {"version": 1, "approved": [{"fingerprint": "abc"}]}
    problems = compat.validate_approvals(bad)
    assert problems


def test_cli_exits_nonzero_on_unapproved_breaking_and_zero_on_additive(tmp_path, capsys):
    old = _spec()
    new = _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}})
    base = tmp_path / "base.json"
    cur = tmp_path / "current.json"
    approvals = tmp_path / "approvals.json"
    base.write_text(json.dumps(old), encoding="utf-8")
    cur.write_text(json.dumps(new), encoding="utf-8")
    approvals.write_text(json.dumps({"version": 1, "approved": []}), encoding="utf-8")

    code = compat.main([
        "--base", str(base), "--current", str(cur),
        "--approvals", str(approvals),
    ])
    assert code == 0

    cur.write_text(json.dumps(old), encoding="utf-8")
    base.write_text(json.dumps(new), encoding="utf-8")
    code = compat.main([
        "--base", str(base), "--current", str(cur),
        "--approvals", str(approvals),
    ])
    assert code == 1
    captured = capsys.readouterr()
    assert "operation_removed" in captured.out + captured.err


def test_cli_accepts_approved_breaking(tmp_path, capsys):
    old = _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}})
    new = _spec()
    changes = compat.classify_spec_changes(old, new)
    breaking = [c for c in changes if c.severity == "breaking"][0]
    base = tmp_path / "base.json"
    cur = tmp_path / "current.json"
    approvals = tmp_path / "approvals.json"
    base.write_text(json.dumps(old), encoding="utf-8")
    cur.write_text(json.dumps(new), encoding="utf-8")
    approvals.write_text(json.dumps({"version": 1, "approved": [{
        "fingerprint": breaking.fingerprint,
        "ticket": "#485",
        "reason": "test approval",
    }]}), encoding="utf-8")

    code = compat.main([
        "--base", str(base), "--current", str(cur),
        "--approvals", str(approvals),
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "approved" in out.lower() or "breaking" in out.lower()


def test_cli_outputs_json_report(tmp_path, capsys):
    old = _spec()
    new = _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}})
    base = tmp_path / "base.json"
    cur = tmp_path / "current.json"
    approvals = tmp_path / "approvals.json"
    base.write_text(json.dumps(old), encoding="utf-8")
    cur.write_text(json.dumps(new), encoding="utf-8")
    approvals.write_text(json.dumps({"version": 1, "approved": []}), encoding="utf-8")
    assert compat.main([
        "--base", str(base), "--current", str(cur),
        "--approvals", str(approvals), "--json",
    ]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["classification"] == "additive"
    assert report["additive_count"] == 1
    assert report["unapproved_breaking_count"] == 0


def test_sync_openapi_refuses_unapproved_breaking_change(monkeypatch, capsys):
    from scripts import sync_openapi as sync

    old = _spec({"/api/v1/items": {"get": _op("/api/v1/items", "get")}})
    new = _spec()
    monkeypatch.setattr(sync, "build_spec", lambda: new)
    monkeypatch.setattr(
        sync.openapi_compat, "resolve_base_spec",
        lambda **_: (old, "test-base"))
    monkeypatch.setattr(
        sync.openapi_compat, "load_approvals",
        lambda *_: {"version": 1, "approved": []})

    code = sync.main([])
    assert code == 1
    captured = capsys.readouterr()
    assert "unapproved breaking" in (captured.out + captured.err).lower()
    assert "operation_removed" in captured.out + captured.err


def test_committed_baseline_is_valid_and_approvals_are_well_formed():
    baseline_path = ROOT / "dev" / "contracts" / "openapi_baseline.json"
    approvals_path = ROOT / "dev" / "contracts" / "openapi_breaking_approvals.json"
    assert baseline_path.exists(), "run dev/scripts/sync_openapi.py to create the baseline"
    assert approvals_path.exists(), "missing breaking approval registry"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert baseline.get("openapi", "").startswith("3.")
    assert baseline.get("paths")
    approvals = json.loads(approvals_path.read_text(encoding="utf-8"))
    assert compat.validate_approvals(approvals) == []
