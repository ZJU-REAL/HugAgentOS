"""Bounded async retry behavior, exercised through the search service."""

import httpx
import pytest
from extensions.mcp_servers.internet_search_mcp import impl
from extensions.mcp_servers.internet_search_mcp.models import SearchRequest


async def _search(monkeypatch, statuses, headers=None):
    """Answer each attempt with the next status; returns the result, attempt count and waits."""
    values = {"INTERNET_SEARCH_ENGINE": "tavily", "TAVILY_API_KEY": "test"}
    monkeypatch.setattr(impl, "get_runtime_value", values.get)
    waited, calls = [], []

    async def no_sleep(delay):
        waited.append(delay)

    monkeypatch.setattr(impl.asyncio, "sleep", no_sleep)

    async def handler(request):
        calls.append(request)
        return httpx.Response(statuses[len(calls) - 1], headers=headers, json={"results": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await impl.SearchService(client).search(SearchRequest(query="test"))
    return result, len(calls), waited


@pytest.mark.parametrize(
    "statuses, attempts, status",
    [([429, 429, 200], 3, "complete"), ([429, 429, 429], 3, "error"), ([400], 1, "error")],
)
async def test_retry_statuses(monkeypatch, statuses, attempts, status):
    result, calls, _ = await _search(monkeypatch, statuses)
    assert (result["status"], calls) == (status, attempts)


async def test_retry_after_is_not_shortened(monkeypatch):
    result, _, waited = await _search(monkeypatch, [429, 200], {"Retry-After": "7"})
    assert result["status"] == "complete" and waited[0] >= 7


async def test_retry_after_outside_budget_reports_failure(monkeypatch):
    result, calls, _ = await _search(monkeypatch, [429], {"Retry-After": "300"})
    assert (result["status"], calls) == ("error", 1)
    assert result["query_statuses"][0]["error_code"] == "http_429"
