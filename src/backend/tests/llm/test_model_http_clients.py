"""Auxiliary model calls go out over the loop's shared connections."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import httpx
import pytest
from core.models import http_clients
from core.models.completions.endpoint import Endpoint
from core.models.completions.single_turn import complete

ENDPOINT = Endpoint(
    base_url="http://up.test/v1",
    api_key="k",
    model_name="m",
    api_protocol="chat_completions",
    thinking_off="not_thinking",
)


@pytest.fixture
def built(monkeypatch):
    """The clients opened; each answers from memory and records the timeouts it was given."""
    real, clients = httpx.AsyncClient, []

    def reply(request):
        client.timeouts.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    def factory(**kwargs):
        nonlocal client
        client = real(**kwargs, transport=httpx.MockTransport(reply))
        client.timeouts = []
        clients.append(client)
        return client

    client = None
    monkeypatch.setattr(http_clients.httpx, "AsyncClient", factory)
    return clients


def test_calls_of_one_loop_share_a_client_that_closes_with_the_loop(built):
    async def two_calls():
        for timeout in (5, 9):
            assert (await complete(ENDPOINT, "q", temperature=0, timeout=timeout)).text == "ok"

    asyncio.run(two_calls())
    asyncio.run(two_calls())

    assert [client.timeouts for client in built] == [[5, 9], [5, 9]]
    assert all(client.is_closed for client in built)


async def test_a_closed_client_is_replaced(built):
    await http_clients.pooled_client().aclose()
    assert (await complete(ENDPOINT, "q", temperature=0)).text == "ok"
    assert len(built) == 2


@pytest.mark.parametrize("key,expected", [("k", "Bearer k"), ("", None), (None, None)])
def test_an_endpoint_without_a_key_gets_no_authorization(key, expected):
    assert http_clients.bearer_headers(key).get("Authorization") == expected


@pytest.mark.parametrize("drops, answered", [(1, True), (2, False)])
async def test_a_kept_connection_the_server_drops_is_tried_once_more(drops, answered):
    body = b'{"choices": [{"message": {"content": "ok"}}]}'
    answer = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
    seen = []

    async def serve(reader, writer):
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                length = next(
                    int(x[15:]) for x in head.lower().split(b"\r\n") if x[:15] == b"content-length:"
                )
                await reader.readexactly(length)
                seen.append(head)
                if 1 < len(seen) <= 1 + drops:
                    break
                writer.write(answer % (len(body), body))
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    endpoint = replace(ENDPOINT, base_url=f"http://127.0.0.1:{port}/v1")
    try:
        assert (await complete(endpoint, "q", temperature=0)).text == "ok"
        if answered:
            assert (await complete(endpoint, "q", temperature=0)).text == "ok"
        else:
            with pytest.raises(httpx.RemoteProtocolError):
                await complete(endpoint, "q", temperature=0)
        assert len(seen) == 3
    finally:
        await http_clients.pooled_client().aclose()
        server.close()
