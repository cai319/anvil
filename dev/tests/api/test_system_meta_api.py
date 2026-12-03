"""v1.8x #227: GET /system/meta compatibility probe."""
from __future__ import annotations

import pytest

from anvil.definition_schema import DEFINITION_SCHEMA_V2
from anvil.version import API_VERSION, EVENT_SCHEMA_VERSION
from tests.conftest import API, auth_headers

pytestmark = pytest.mark.usefixtures("client")


async def test_system_meta_returns_all_versions(client):
    r = await client.get(f"{API}/system/meta", headers=auth_headers())
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["schema_version"] >= 4
    assert body["target_schema_version"] == 5
    assert body["definition_schema_version"] == DEFINITION_SCHEMA_V2
    assert body["api_version"] == API_VERSION
    assert body["event_schema_version"] == EVENT_SCHEMA_VERSION
    assert body["build_version"]
    assert body["database_schema_version"] == body["schema_version"]


async def test_system_meta_reports_v4_to_v5_conversion(client):
    body = (await client.get(f"{API}/system/meta", headers=auth_headers())).json()
    assert body["conversion_required"] is True
    assert body["conversion_status"] == "requires-1.8x-conversion"


async def test_system_meta_is_documented_with_a_typed_response(app):
    spec = app.openapi()
    operation = spec["paths"][f"{API}/system/meta"]["get"]
    ref = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.rsplit("/", 1)[-1] == "SystemMetaOut"
