"""Fetch response contract and explicit truncation."""

import json

import httpx
import pytest
from core.llm.citations.allocator import AnchorAllocator
from core.llm.citations.anchor import annotate_tool_result
from extensions.mcp_servers.web_fetch_mcp import impl

URL = "https://example.org/doc"


@pytest.fixture
def serve(monkeypatch):
    real_client = httpx.AsyncClient

    def install(text):
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, text=text))
        monkeypatch.setattr(
            impl.httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw)
        )

    return install


async def test_fetch_keeps_url_title_and_marks_truncation(serve):
    serve("<html><title>Reference</title><body><p>abcdef</p></body></html>")
    result = await impl.fetch_url(URL, max_chars=3)
    assert (result["url"], result["final_url"], result["title"]) == (URL, URL, "Reference")
    assert result["content_truncated"] is True
    assert result["returned_chars"] == len(result["result"]) == 3


async def test_download_budget_is_visible_and_source_is_citable(serve, monkeypatch):
    serve("a" * 40)
    monkeypatch.setattr(impl, "MAX_RESPONSE_BYTES", 16)
    result = await impl.fetch_url(URL, extract_mode="html")
    assert result["download_truncated"] is True and result["content_truncated"] is True
    assert result["result"] == "a" * 16
    _, citations = annotate_tool_result(
        "web_fetch", "fetch1", json.dumps(result), AnchorAllocator()
    )
    assert [c.url for c in citations] == [URL]


async def test_exact_content_limit_is_not_marked_truncated(serve):
    serve("abcd")
    result = await impl.fetch_url(URL, extract_mode="html", max_chars=4)
    assert (result["result"], result["content_truncated"]) == ("abcd", False)
