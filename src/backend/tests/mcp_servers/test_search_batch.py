"""Search contract tests: real async HTTP boundary, no external API calls."""

import asyncio
import json
from datetime import date

import httpx
import pytest
from pydantic import ValidationError

from core.llm.citations.allocator import AnchorAllocator
from core.llm.citations.anchor import annotate_tool_result
from core.llm.mcp.client import _http_transport_timeout
from extensions.mcp_servers.internet_search_mcp import impl, server
from extensions.mcp_servers.internet_search_mcp.impl import SearchService
from extensions.mcp_servers.internet_search_mcp.merge import merge_sources
from extensions.mcp_servers.internet_search_mcp.models import SearchRequest
from extensions.mcp_servers.internet_search_mcp.providers import (
    DEEPSEEK_QUERY_CHARS,
    MAX_PRIORITY_SITES,
    ProviderConfig,
    QueryTooLong,
    build_request,
    parse_priority_sites,
)

SITES = ("a.gov.cn", "b.org.cn")
_ENGINE_KEYS = {
    "baidu": "BAIDU_API_KEY",
    "deepseek": "DEEPSEEK_SEARCH_API_KEY",
    "langsearch": "LANGSEARCH_API_KEY",
    "tavily": "TAVILY_API_KEY",
}


def _set_engine(monkeypatch, engine: str, api_key: str = "test", **extra) -> dict:
    settings = {"INTERNET_SEARCH_ENGINE": engine, _ENGINE_KEYS[engine]: api_key, **extra}
    monkeypatch.setattr(impl, "get_runtime_value", settings.get)
    return settings


def _langsearch_ok(values):
    return httpx.Response(200, json={"code": 200, "data": {"webPages": {"value": values}}})


async def _run_search(handler, request: SearchRequest, **service_kwargs):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await SearchService(client, **service_kwargs).search(request)


async def test_parallel_round_robin_deduplicates_and_preserves_dates(monkeypatch):
    _set_engine(monkeypatch, "langsearch")
    entered = 0
    barrier = asyncio.Event()

    async def handler(request):
        nonlocal entered
        query = json.loads(request.content)["query"]
        entered += 1
        if entered == 2:
            barrier.set()
        await asyncio.wait_for(barrier.wait(), 1)
        return _langsearch_ok(
            [
                {"name": query, "url": "https://example.org/shared", "summary": "English source", "datePublished": "2026-09-20"},
                {"name": query, "url": f"https://example.org/{query}", "summary": query},
            ]
        )

    result = await _run_search(handler, SearchRequest(queries=["A", "B"], max_results=8))
    assert result["status"] == "complete"
    assert [r["url"] for r in result["results"]] == [
        "https://example.org/shared",
        "https://example.org/A",
        "https://example.org/B",
    ]
    assert result["results"][0]["matched_queries"] == [0, 1]
    assert result["results"][0]["published_date"] == "2026-09-20"


def test_removed_filter_and_malformed_topic_are_rejected():
    with pytest.raises(ValidationError):
        SearchRequest(query="test", cn_only=True)
    with pytest.raises(ValidationError):
        SearchRequest(query="test", topic={"query": "test"})


@pytest.mark.parametrize(
    "arguments",
    [
        {"query": "A", "queries": ["B"]},
        {"queries": []},
        {"queries": ["a", "b", "c", "d", "e"]},
        {"query": "A", "max_results": 9},
        {"query": "A", "max_results": True},
        {"query": "A", "include_raw_content": "false"},
    ],
)
def test_invalid_inputs(arguments):
    with pytest.raises(ValidationError):
        SearchRequest(**arguments)


def test_query_normalization():
    assert SearchRequest(queries=[" A ", "", "A", "B"]).query_list() == ["A", "B"]


@pytest.mark.parametrize("engine", ["baidu", "deepseek", "langsearch", "tavily"])
async def test_provider_contract_and_country(monkeypatch, engine):
    settings = _set_engine(monkeypatch, engine)
    calls = []

    async def handler(request):
        calls.append(json.loads(request.content))
        source = {
            "title": "English official docs",
            "url": "https://example.org",
            "content": "Only English",
            "published_date": "2026-09-20",
        }
        if engine == "baidu":
            payload = {"references": [{**source, "date": "2026-09-20"}]}
        elif engine == "deepseek":
            payload = {
                "results": [
                    {
                        "title": source["title"],
                        "url": source["url"],
                        "summary": source["content"],
                        "date": "2026-09-20T16:00:00Z",
                        "rerank_score": 2.0,
                    }
                ]
            }
        elif engine == "langsearch":
            return _langsearch_ok(
                [{"name": source["title"], "url": source["url"], "summary": source["content"], "datePublished": "2026-09-20"}]
            )
        else:
            payload = {"results": [source]}
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(client)
        result = await service.search(SearchRequest(query="docs"))
        assert len(result["results"]) == 1 and "country" not in calls[-1]
        if engine == "baidu":
            assert result["results"][0]["date_raw"] == "2026-09-20"
        if engine == "tavily":
            settings["INTERNET_SEARCH_COUNTRY"] = "china"
            await service.search(SearchRequest(query="docs"))
            assert calls[-1]["country"] == "china"
            await service.search(SearchRequest(query="docs", topic="news"))
            assert "country" not in calls[-1]


async def test_deepseek_request_and_result_mapping(monkeypatch):
    _set_engine(monkeypatch, "deepseek", api_key="sk")
    calls = []

    async def handler(request):
        calls.append((request, json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "rerank_score": 2.4,
                        "title": "Relevant",
                        "url": "https://example.org/a",
                        "snippet": "short",
                        "summary": "long model summary",
                        "content": "full page",
                        "date": "2026-10-01T16:00:00Z",
                        "authority": 3,
                    },
                    {"rerank_score": 0.1, "title": "Noise", "url": "https://example.org/noise", "snippet": "noise"},
                    {"title": "Unscored", "url": "https://example.org/b", "snippet": "only"},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(client)
        result = await service.search(SearchRequest(query="docs", max_results=3, include_raw_content=True))
        request, payload = calls[-1]
        assert str(request.url) == "https://api.deepseek.com/v1/tools/search"
        assert request.headers["Authorization"] == "Bearer sk"
        assert payload == {"query": "docs", "count": 6, "need_content": True}
        assert [r["url"] for r in result["results"]] == ["https://example.org/a", "https://example.org/b"]
        first = result["results"][0]
        assert (first["content"], first["raw_content"], first["published_date"]) == (
            "long model summary",
            "full page",
            "2026-10-01T16:00:00Z",
        )
        assert result["results"][1]["content"] == "only"

        await service.search(SearchRequest(query="fed rate", topic="news"))
        news_query = calls[-1][1]["query"]
        assert news_query.startswith("fed rate after:")
        assert date.fromisoformat(news_query.rsplit(":", 1)[1]) < date.today()
        assert calls[-1][1]["need_content"] is False

        sent = len(calls)
        too_long = await service.search(SearchRequest(query="x" * 129))
        assert len(calls) == sent and too_long["status"] == "error"
        assert too_long["query_statuses"][0]["error_code"] == "query_too_long"


async def test_deepseek_rejects_malformed_results(monkeypatch):
    _set_engine(monkeypatch, "deepseek", api_key="sk")
    result = await _run_search(
        lambda request: httpx.Response(200, json={"results": ["not a row"]}),
        SearchRequest(query="a"),
    )
    assert result["query_statuses"][0]["error_code"] == "invalid_response"


async def test_partial_failure_still_gets_citations(monkeypatch):
    _set_engine(monkeypatch, "tavily")

    async def handler(request):
        if json.loads(request.content)["query"] == "bad":
            return httpx.Response(401, json={"error": "secret provider details"})
        return httpx.Response(
            200, json={"results": [{"title": "docs", "url": "https://example.org", "content": "proof"}]}
        )

    result = await _run_search(handler, SearchRequest(queries=["good", "bad"]))
    assert result["status"] == "partial" and result["query_statuses"][1]["error_code"] == "http_401"
    assert "secret provider" not in json.dumps(result)
    text, citations = annotate_tool_result("internet_search", "call1", json.dumps({"result": result}), AnchorAllocator())
    assert len(citations) == 1 and json.loads(text)["result"]["results"][0]["cite_id"]


async def test_deadline_keeps_completed_queries_and_cleans_up(monkeypatch):
    _set_engine(monkeypatch, "tavily")
    exited = asyncio.Event()

    async def handler(request):
        if json.loads(request.content)["query"] == "slow":
            try:
                await asyncio.Event().wait()
            finally:
                exited.set()
        return httpx.Response(200, json={"results": []})

    result = await _run_search(handler, SearchRequest(queries=["fast", "slow"]), batch_timeout=0.05)
    assert exited.is_set() and result["status"] == "partial"
    assert result["query_statuses"][1]["error_code"] == "timeout"


async def test_caller_cancellation_releases_tasks_and_capacity(monkeypatch):
    _set_engine(monkeypatch, "tavily")
    started, exited = asyncio.Event(), asyncio.Event()

    async def handler(request):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(client)
        task = asyncio.create_task(service.search(SearchRequest(query="A")))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert exited.is_set()
        second = asyncio.create_task(service.search(SearchRequest(query="B")))
        await asyncio.sleep(0)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second


def test_merge_limits_and_url_identity():
    source = lambda url: {"url": url, "title": "doc", "content": "x" * 3000, "raw_content": "y" * 9000}
    result = merge_sources(
        [
            {"results": [source("https://EXAMPLE.org:443/a"), source("https://example.org/a?x=1"), source("https://example.org/c")]},
            {"results": [source("https://example.org/a"), source("https://example.org/a?x=2"), source("https://example.org/d")]},
        ],
        3,
    )
    assert [r["url"] for r in result["results"]] == [
        "https://EXAMPLE.org:443/a",
        "https://example.org/a?x=1",
        "https://example.org/a?x=2",
    ]
    assert result["results"][0]["matched_queries"] == [0, 1]
    assert result["results_limited"] is True
    assert all(r["content_truncated"] for r in result["results"])
    assert sum(len(r["content"]) + len(r["raw_content"]) for r in result["results"]) <= 24000
    assert result["upstream_truncated"] is None


async def test_mcp_rejects_removed_argument():
    with pytest.raises(ValidationError):
        await server.mcp.call_tool("internet_search", {"query": "a", "cn_only": True})


async def test_two_mcp_sessions_share_capacity_and_close_client(monkeypatch):
    from mcp import Client
    from tests.llm.test_mcp_parallel_execution import probe_server

    _set_engine(monkeypatch, "tavily")
    real_client = httpx.AsyncClient
    clients = []
    started = maximum = active = 0
    saturated, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        nonlocal started, maximum, active
        started += 1
        active += 1
        maximum = max(maximum, active)
        if active == 8:
            saturated.set()
        try:
            await release.wait()
            return httpx.Response(200, json={"results": [{"url": "https://example.org", "content": "proof"}]})
        finally:
            active -= 1

    def client_factory(**kwargs):
        client = real_client(transport=httpx.MockTransport(handler), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(server.httpx, "AsyncClient", client_factory)

    async with probe_server(server.mcp) as (url, _):
        async with Client(url) as first, Client(url) as second:
            assert len(clients) == 1
            calls = [
                asyncio.create_task(first.call_tool("internet_search", {"queries": ["a", "b", "c", "d"], "max_results": 8})),
                asyncio.create_task(second.call_tool("internet_search", {"queries": ["e", "f", "g", "h"], "max_results": 8})),
                asyncio.create_task(second.call_tool("internet_search", {"query": "i"})),
            ]
            await asyncio.wait_for(saturated.wait(), 2)
            await asyncio.sleep(0.01)
            assert started == 8
            release.set()
            results = await asyncio.gather(*calls)
            assert all(not r.is_error for r in results) and maximum == 8
            assert json.loads(results[0].content[0].text)["result"]["status"] == "complete"
            assert (await first.call_tool("internet_search", {"query": "a", "cn_only": True})).is_error
        assert not clients[0].is_closed
    assert clients[0].is_closed


async def test_oversize_search_response_is_a_query_failure(monkeypatch):
    _set_engine(monkeypatch, "tavily")
    monkeypatch.setattr(impl, "MAX_RESPONSE_BYTES", 20)
    result = await _run_search(lambda request: httpx.Response(200, content=b"x" * 21), SearchRequest(query="a"))
    assert result["status"] == "error" and result["query_statuses"][0]["error_code"] == "response_too_large"


def test_round_robin_caps_at_eight_sources():
    batches = [
        {"results": [{"url": f"https://example.org/{q}{rank}", "content": "proof"} for rank in range(1, 4)]}
        for q in "ABCD"
    ]
    result = merge_sources(batches, 8)
    assert [r["url"].rsplit("/", 1)[-1] for r in result["results"]] == ["A1", "B1", "C1", "D1", "A2", "B2", "C2", "D2"]
    assert result["results_limited"]


def test_search_transport_allows_structured_deadline_result():
    assert _http_transport_timeout("internet_search", {}, 120) == 50.0
    assert _http_transport_timeout("internet_search", {"transport_timeout": 12}, 120) == 12.0


def test_priority_sites_are_normalized_and_bounded():
    assert parse_priority_sites(
        "https://science.example.org/col/a.html， exams.example.com;SCIENCE.example.org not_a_host\n"
    ) == ("science.example.org", "exams.example.com")
    assert parse_priority_sites("") == ()
    many = ",".join(f"s{i}.example.org" for i in range(MAX_PRIORITY_SITES + 5))
    assert len(parse_priority_sites(many)) == MAX_PRIORITY_SITES


@pytest.mark.parametrize(
    ("engine", "field", "value"),
    [
        ("langsearch", "includeDomains", list(SITES)),
        ("tavily", "include_domains", list(SITES)),
        ("baidu", "search_filter", {"match": {"site": list(SITES)}}),
        ("deepseek", "query", "q site:a.gov.cn OR site:b.org.cn"),
    ],
)
def test_site_restricted_requests(engine, field, value):
    config = ProviderConfig(engine, "key")
    _, _, payload = build_request(config, "q", SearchRequest(query="q"), SITES)
    assert payload[field] == value and "include_domains_mode" not in payload
    _, _, plain = build_request(config, "q", SearchRequest(query="q"))
    assert not {"includeDomains", "include_domains", "search_filter"} & plain.keys()


def test_deepseek_site_clauses_respect_query_limit():
    config = ProviderConfig("deepseek", "key")
    sites = tuple(f"site{i}.example.gov.cn" for i in range(10))
    _, _, payload = build_request(config, "q", SearchRequest(query="q", topic="news"), sites)
    assert len(payload["query"]) <= DEEPSEEK_QUERY_CHARS
    assert payload["query"].startswith("q site:site0.example.gov.cn OR site:") and " after:" in payload["query"]
    with pytest.raises(QueryTooLong):
        build_request(config, "x" * 120, SearchRequest(query="x"), sites)


async def test_priority_site_results_come_first(monkeypatch):
    _set_engine(monkeypatch, "langsearch", INTERNET_SEARCH_PRIORITY_SITES="science.example.org")
    payloads = []

    def handler(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        if payload.get("includeDomains"):
            return _langsearch_ok([{"name": "公示", "url": "https://science.example.org/a", "summary": "s"}])
        return _langsearch_ok(
            [
                {"name": "x", "url": "https://news.example.org/x", "summary": "s"},
                {"name": "dup", "url": "https://science.example.org/a", "summary": "s"},
            ]
        )

    result = await _run_search(handler, SearchRequest(query="公示", max_results=8))
    assert sorted(bool(p.get("includeDomains")) for p in payloads) == [False, True]
    assert result["status"] == "complete"
    assert [r["url"] for r in result["results"]] == ["https://science.example.org/a", "https://news.example.org/x"]
    assert result["results"][0]["priority_site"] is True and "priority_site" not in result["results"][1]
    assert result["priority_sites"]["sites"] == ["science.example.org"]
    assert result["priority_sites"]["query_statuses"][0]["returned_count"] == 1


async def test_failed_priority_pass_keeps_normal_results(monkeypatch):
    _set_engine(monkeypatch, "langsearch", INTERNET_SEARCH_PRIORITY_SITES="science.example.org")

    def handler(request):
        if json.loads(request.content).get("includeDomains"):
            return httpx.Response(400, json={})
        return _langsearch_ok([{"name": "x", "url": "https://news.example.org/x", "summary": "s"}])

    result = await _run_search(handler, SearchRequest(query="q"))
    assert result["status"] == "partial" and result["query_statuses"][0]["status"] == "ok"
    assert result["priority_sites"]["query_statuses"][0]["error_code"] == "http_400"
    assert [r["url"] for r in result["results"]] == ["https://news.example.org/x"]


def test_http_and_https_forms_are_one_source():
    rows = [
        {"title": "a", "url": "https://science.example.org/a", "content": "x"},
        {"title": "a", "url": "http://science.example.org/a", "content": "x"},
        {"title": "b", "url": "http://science.example.org:8080/a", "content": "x"},
    ]
    result = merge_sources([{"results": rows}], 8)
    assert [r["url"] for r in result["results"]] == ["https://science.example.org/a", "http://science.example.org:8080/a"]
