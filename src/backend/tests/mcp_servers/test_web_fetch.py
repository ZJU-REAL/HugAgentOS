"""Fetch response contract and explicit truncation."""

import json

import httpx
import pytest
from core.agent.citations.allocator import AnchorAllocator
from core.agent.citations.anchor import annotate_tool_result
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


def test_blocks_are_removed_exactly_as_by_the_expressions_they_replace():
    import random
    import re

    pieces = [
        "<style",
        "<STYLE a>",
        "</style>",
        "</Style>",
        "<script>",
        "</script>",
        ">",
        "<",
        "x",
        "\n",
        "<b>",
        " ",
    ]
    rng = random.Random(7)
    for _ in range(4000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randrange(14)))
        flags = re.DOTALL | re.IGNORECASE
        assert impl._without_blocks(text, "style") == re.sub(
            r"<style[^>]*>.*?</style>", "", text, flags=flags
        ), text
        assert impl._without_blocks(text, "(?:style|script)", close=r"(?=<)|\Z") == re.sub(
            r"<(?:style|script)[^>]*>[^<]*", "", text, flags=re.IGNORECASE
        ), text


def test_a_page_made_to_be_slow_is_not():
    import time

    started = time.monotonic()
    # The first took minutes at the download limit, the second filled the memory.
    impl._extract("<p>" + "&lt;style&gt; x " * 100_000 + "</p>", "text")
    wide = (
        "<table>"
        + "<tr><td>a</td></tr>" * 20_000
        + "<tr>"
        + "<td>b</td>" * 20_000
        + "</tr></table>"
    )
    _title, content = impl._extract(wide, "markdown")
    assert impl.MAX_CONTENT_CHARS < len(content) < 5 * impl.MAX_CONTENT_CHARS
    assert time.monotonic() - started < 20


@pytest.mark.parametrize(
    "body, header, expected",
    [
        ('<meta charset="gb2312"><p>产业链</p>'.encode("gb18030"), "text/html", "产业链"),
        ('<meta charset="gb2312"><p>产业链</p>'.encode("utf-8"), "text/html", "产业链"),
        ("<p>产业链</p>".encode("gb18030"), "text/html; charset=gbk", "产业链"),
        ("<p>产业链</p>".encode("utf-8")[:-7], "text/html", "产业"),
    ],
)
async def test_the_charset_of_the_page_itself_counts(monkeypatch, body, header, expected):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, content=body, headers={"content-type": header})
    )
    monkeypatch.setattr(
        impl.httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw)
    )
    result = (await impl.fetch_url(URL))["result"]
    assert result.rstrip("\ufffd") == expected
