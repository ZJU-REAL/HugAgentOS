"""协议探测：靠 HTTP 状态判定路由存在与否，探不出来就什么都不写。"""
from __future__ import annotations

import json

import httpx
import pytest
from core.models.constants import PROTOCOL_CHAT, PROTOCOL_RESPONSES
from core.models.providers.protocol_probe import detect_api_protocol

_CONSUMED = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "口令是 KQ7413"}]}]}
_IGNORED = {
    "output": [
        {"type": "message", "content": [{"type": "output_text", "text": "我来查一下"}]},
        {"type": "function_call", "name": "probe_get_token", "arguments": "{}"},
    ]
}
_UNCLEAR = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "嗯"}]}]}


@pytest.fixture
def probe(mock_httpx_transport):
    """Run the probe against replies to the route probe (an exception is raised) and the round trip."""

    async def run(status=400, round_trip=_CONSUMED, round_trip_status=200, base_url="http://up.test/v1", api_key="k"):
        requests = []

        def reply(request):
            requests.append(request)
            if len(requests) > 1:
                return httpx.Response(round_trip_status, json=round_trip)
            if isinstance(status, Exception):
                raise status
            return httpx.Response(status)

        mock_httpx_transport(reply)
        result = await detect_api_protocol(base_url=base_url, api_key=api_key, model_name="m")
        return result, requests

    return run


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replies,expected_protocol,expected_calls",
    [
        ({"status": 200}, PROTOCOL_RESPONSES, 2),
        ({"status": 422}, PROTOCOL_RESPONSES, 2),
        ({"status": 500}, PROTOCOL_RESPONSES, 2),
        ({"status": 404}, PROTOCOL_CHAT, 1),
        ({"status": 405}, PROTOCOL_CHAT, 1),
        ({"status": 501}, PROTOCOL_CHAT, 1),
        ({"status": 401}, "", 1),
        ({"status": 403}, "", 1),
        ({"status": httpx.ConnectError("boom")}, "", 1),
        ({"base_url": ""}, "", 0),
        ({"round_trip": _IGNORED}, PROTOCOL_CHAT, 2),
        ({"round_trip_status": 500}, "", 2),
        ({"round_trip": _UNCLEAR}, "", 2),
    ],
    ids=[
        "exists-200", "exists-422", "exists-500", "missing-404", "missing-405", "missing-501",
        "auth-401", "auth-403", "unreachable", "empty-base-url",
        "drops-tool-result", "inconclusive-500", "inconclusive-text",
    ],
)
async def test_detect_api_protocol_matrix(probe, replies, expected_protocol, expected_calls):
    result, requests = await probe(**replies)
    assert (bool(result.found), result.protocol) == (bool(expected_protocol), expected_protocol)
    assert len(requests) == expected_calls


@pytest.mark.asyncio
async def test_route_probe_cannot_bill_tokens_and_the_round_trip_replays_a_tool_result(probe):
    _, (route, round_trip) = await probe(base_url="http://up.test/v1/")
    assert str(route.url) == "http://up.test/v1/responses"
    assert json.loads(route.content) == {"model": "m"}  # no input, nothing to generate
    assert route.headers["Authorization"] == "Bearer k"
    body = json.loads(round_trip.content)
    kinds = ["message", "function_call", "function_call_output"]
    assert [item["type"] for item in body["input"]] == kinds
    assert body["max_output_tokens"] <= 512


@pytest.mark.asyncio
async def test_anonymous_endpoint_sends_no_auth_header(probe):
    _, requests = await probe(api_key="")
    assert "Authorization" not in requests[0].headers
