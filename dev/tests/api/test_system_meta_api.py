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

    assert body["schema_version"] == 5
    assert body["target_schema_version"] == 5
    assert body["definition_schema_version"] == DEFINITION_SCHEMA_V2
    assert body["api_version"] == API_VERSION
    assert body["event_schema_version"] == EVENT_SCHEMA_VERSION
    assert body["build_version"]
    assert body["database_schema_version"] == body["schema_version"] == 5


async def test_system_meta_reports_v5_as_up_to_date(client):
    body = (await client.get(f"{API}/system/meta", headers=auth_headers())).json()
    assert body["conversion_required"] is False
    assert body["conversion_status"] == "up-to-date"


def test_system_meta_reports_a_v4_database_as_conversion_required():
    """The probe must keep flagging a v4 database as needing conversion."""
    from anvil.api.system import _conversion_status

    assert _conversion_status(4) == (True, "requires-1.8x-conversion")
    assert _conversion_status(None) == (True, "requires-1.8x-conversion")
    assert _conversion_status(5) == (False, "up-to-date")


async def test_system_meta_is_documented_with_a_typed_response(app):
    spec = app.openapi()
    operation = spec["paths"][f"{API}/system/meta"]["get"]
    ref = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.rsplit("/", 1)[-1] == "SystemMetaOut"


async def test_system_meta_reports_schema_migration_state(client):
    body = (await client.get(f"{API}/system/meta", headers=auth_headers())).json()
    assert body["migration_state"] == "up_to_date"
    migration = body["migration"]
    assert migration["state"] == "up_to_date"
    assert migration["schema_version"] == 5
    assert migration["current_version"] == 5
    assert migration["target_version"] == 5
    assert migration["pending"] == []
    assert migration["failed"] == []
    assert "schema.base" in migration["applied"]
