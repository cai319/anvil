"""Local Anvil CLI endpoints must bypass host HTTP proxies.

Regression: on macOS with a system proxy, httpx's default ``trust_env`` sent
``http://127.0.0.1:7317`` through the proxy and returned an empty 502, so every
agent ``anvil`` CLI call failed while direct ``curl`` worked.
"""
from __future__ import annotations

import pytest

from anvil_cli import common


@pytest.mark.parametrize("endpoint, expected", [
    ("http://127.0.0.1:7317", True),
    ("http://localhost:7317", True),
    ("http://[::1]:7317", True),
    ("http://127.0.0.2:7317", True),
    ("http://10.0.0.5:7317", False),
    ("https://anvil.example.com", False),
    ("not-a-url", False),
])
def test_is_loopback_endpoint(endpoint, expected):
    assert common._is_loopback_endpoint(endpoint) is expected


def test_client_bypasses_env_proxy_for_loopback(monkeypatch):
    monkeypatch.setattr(common, "ENDPOINT", "http://127.0.0.1:7317")
    with common._client() as client:
        assert client._trust_env is False


def test_client_keeps_env_proxy_for_remote(monkeypatch):
    monkeypatch.setattr(common, "ENDPOINT", "https://anvil.example.com")
    with common._client() as client:
        assert client._trust_env is True
