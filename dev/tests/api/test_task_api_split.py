"""Ticket #189: task API route modules are split without contract drift.

The fixture ``tests/fixtures/task_api_contract.json`` was captured from the
pre-split ``anvil.api.tasks`` module. It pins, in registration order, every task
route's path, methods, status code, response model, dependency set and schema
inclusion, plus the OpenAPI path operations and referenced component schemas.

The split may move handlers into resource modules, but these assertions keep the
external HTTP/OpenAPI contract and the old import path intact.
"""
from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "task_api_contract.json"


def _walk_routes(routes):
    for route in routes:
        if getattr(route, "endpoint", None) is not None:
            yield route
            continue
        nested = getattr(route, "original_router", None)
        if nested is not None:
            yield from _walk_routes(getattr(nested, "routes", []))
            continue
        if hasattr(route, "routes"):
            yield from _walk_routes(route.routes)


def _dependency_names(dependant, seen=None):
    seen = seen if seen is not None else []
    for dep in dependant.dependencies:
        call = dep.call
        if call is not None:
            seen.append(
                f"{getattr(call, '__module__', '')}.{getattr(call, '__name__', repr(call))}")
        _dependency_names(dep, seen)
    return seen


def _response_model_name(route):
    model = getattr(route, "response_model", None)
    if model is None:
        return None
    return getattr(model, "__name__", str(model))


def _route_inventory(app):
    inventory = []
    for route in _walk_routes(app.routes):
        endpoint = getattr(route, "endpoint", None)
        if endpoint is None:
            continue
        module = getattr(endpoint, "__module__", "")
        if not (module == "anvil.api.tasks" or module.startswith("anvil.api.tasks.")):
            continue
        inventory.append({
            "path": route.path,
            "methods": sorted(route.methods),
            "name": getattr(route, "name", None),
            "endpoint": endpoint.__name__,
            "status_code": getattr(route, "status_code", None),
            "response_model": _response_model_name(route),
            "dependencies": sorted(_dependency_names(route.dependant)),
            "include_in_schema": getattr(route, "include_in_schema", None),
        })
    return inventory


def _task_openapi(app):
    spec = app.openapi()
    task_paths = {
        path: item for path, item in spec["paths"].items()
        if path.startswith("/api/v1/tasks")
        or path.startswith("/api/v1/delegation-requests")
    }
    refs: set[str] = set()
    for item in task_paths.values():
        raw = json.dumps(item)
        refs.update(
            part.split('"', 1)[0]
            for part in raw.split('"#/components/schemas/')[1:]
        )
    schemas = {
        name: spec["components"]["schemas"][name]
        for name in sorted(refs) if name in spec["components"]["schemas"]
    }
    return task_paths, schemas


def _contract():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_task_router_inventory_matches_contract(app):
    expected = _contract()["inventory"]
    actual = _route_inventory(app)
    assert actual == expected


def test_task_openapi_paths_and_schemas_match_contract(app):
    expected = _contract()
    paths, schemas = _task_openapi(app)
    canonical = json.dumps(
        {"openapi_paths": paths, "openapi_schemas": schemas},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert len(paths) == expected["openapi_path_count"]
    assert len(schemas) == expected["openapi_schema_count"]
    assert digest == expected["openapi_task_contract_sha256"], (
        "task API OpenAPI paths/schemas drifted; if the change is intentional, "
        "regenerate tests/fixtures/task_api_contract.json from the new spec")


def test_old_import_path_still_reexports_router_and_helpers():
    from anvil.api import tasks

    assert tasks.router is not None
    assert tasks.delegation_request_router is not None
    # Split by resource/action, not one module: the paths are distributed over
    # several task submodules instead of the former single route file.
    modules = {route.endpoint.__module__ for route in tasks.router.routes}
    assert len(modules) >= 8, sorted(modules)
    for module in modules:
        assert module.startswith("anvil.api.tasks."), module


def test_task_api_package_has_resource_modules():
    tasks = importlib.import_module("anvil.api.tasks")
    assert Path(tasks.__file__).name == "__init__.py", tasks.__file__
    for name in (
        "crud", "deliverables", "knowledge", "knowledge_repos", "timeline",
        "lifecycle", "claims", "delegations", "conversation", "decisions",
        "planning", "clarification", "dispatches",
    ):
        importlib.import_module(f"anvil.api.tasks.{name}")
