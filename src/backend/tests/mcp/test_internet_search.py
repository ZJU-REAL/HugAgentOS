"""Tests for the provider-neutral internet search MCP implementation."""

from __future__ import annotations
from core.foundation.config.store import system_config

import asyncio

import pytest

from core.foundation.infra.probes import service_probes
from extensions.mcp_servers.constants import DEEPSEEK_SEARCH_URL, LANGSEARCH_SEARCH_URL


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = "fake response"

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


class _FakeAsyncClient:
    calls: list[dict] = []
    response = _FakeResponse({"code": 200, "msg": "ok"})

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def post(self, url: str, **kwargs):
        self.__class__.calls.append({"url": url, **kwargs})
        return self.__class__.response


LANGSEARCH_BODY = {"query": "test", "freshness": "noLimit", "summary": False, "count": 1}


@pytest.mark.parametrize(
    "probe, payload, status, url, body, error",
    [
        (
            "test_langsearch",
            {"code": 200, "msg": "ok"},
            200,
            LANGSEARCH_SEARCH_URL,
            LANGSEARCH_BODY,
            None,
        ),
        (
            "test_langsearch",
            {"code": 401, "msg": "invalid key"},
            200,
            LANGSEARCH_SEARCH_URL,
            LANGSEARCH_BODY,
            "invalid key",
        ),
        (
            "test_deepseek_search",
            {"results": []},
            200,
            DEEPSEEK_SEARCH_URL,
            {"query": "test", "count": 1},
            None,
        ),
        (
            "test_deepseek_search",
            {"error": {"message": "Authentication Fails"}},
            401,
            DEEPSEEK_SEARCH_URL,
            {"query": "test", "count": 1},
            "HTTP 401",
        ),
    ],
)
def test_connectivity_check_reads_the_api_answer(
    monkeypatch, probe, payload, status, url, body, error
) -> None:
    _FakeAsyncClient.calls = []
    _FakeAsyncClient.response = _FakeResponse(payload, status_code=status)
    monkeypatch.setattr(service_probes.httpx, "AsyncClient", _FakeAsyncClient)

    result = asyncio.run(getattr(service_probes, probe)("test-key"))

    assert result["success"] is (error is None)
    assert result["error"] is None if error is None else error in result["error"]
    headers = {"Authorization": "Bearer test-key", "Content-Type": "application/json"}
    assert _FakeAsyncClient.calls[0] == {"url": url, "headers": headers, "json": body}


def test_service_group_uses_only_selected_engine_key(monkeypatch) -> None:
    class _FakeConfigService:
        values = {
            "internet_search.engine": "langsearch",
            "internet_search.tavily_api_key": "wrong-tavily-key",
            "internet_search.langsearch_api_key": "selected-langsearch-key",
        }

        def get(self, key: str):
            return self.values.get(key)

    captured: list[str] = []

    async def _fake_test_langsearch(api_key: str) -> dict:
        captured.append(api_key)
        return {"success": True, "latency_ms": 1, "error": None}

    monkeypatch.setattr(
        system_config.SystemConfigService,
        "get_instance",
        classmethod(lambda cls: _FakeConfigService()),
    )
    monkeypatch.setattr(service_probes, "test_langsearch", _fake_test_langsearch)

    result = asyncio.run(service_probes.test_service_group("internet_search"))

    assert result["success"] is True
    assert captured == ["selected-langsearch-key"]
