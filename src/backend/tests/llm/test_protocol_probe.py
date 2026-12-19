"""协议探测：靠 HTTP 状态判定路由存在与否，探不出来就什么都不写。"""
from __future__ import annotations

import httpx
import pytest
from core.models.constants import PROTOCOL_CHAT, PROTOCOL_RESPONSES
from core.models.providers import protocol_probe
from core.models.providers.protocol_probe import detect_api_protocol

_CONSUMED = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "口令是 KQ7413"}]}]}
_IGNORED = {
    "output": [
        {"type": "message", "content": [{"type": "output_text", "text": "我来查一下"}]},
        {"type": "function_call", "name": "probe_get_token", "arguments": "{}"},
    ]
}


def _stub(monkeypatch, *, status: int = 400, body: str = "", raises: Exception | None = None, round_trip: dict | None = None, round_trip_status: int = 200):
    captured: dict = {"calls": []}

    class _Client:
        def __init__(self, *a, **kw):
            captured["timeout"] = kw.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            captured["calls"].append(json)
            captured.setdefault("url", url)
            captured.setdefault("headers", headers or {})
            captured.setdefault("json", json)
            if len(captured["calls"]) == 1:
                if raises is not None:
                    raise raises
                return httpx.Response(status, text=body)
            return httpx.Response(round_trip_status, json=_CONSUMED if round_trip is None else round_trip)

    monkeypatch.setattr(protocol_probe.httpx, "AsyncClient", _Client)
    return captured


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stub_kwargs,base_url,api_key,expected_found,expected_protocol,expected_calls",
    [
        ({"status": 200}, "http://up.test/v1", "k", True, PROTOCOL_RESPONSES, 2),
        ({"status": 400}, "http://up.test/v1", "k", True, PROTOCOL_RESPONSES, 2),
        ({"status": 422}, "http://up.test/v1", "k", True, PROTOCOL_RESPONSES, 2),
        ({"status": 500}, "http://up.test/v1", "k", True, PROTOCOL_RESPONSES, 2),
        ({"status": 404, "body": '{"error":"Not Found"}'}, "http://relay.test/api/v1", "k", True, PROTOCOL_CHAT, 1),
        ({"status": 405, "body": '{"error":"Not Found"}'}, "http://relay.test/api/v1", "k", True, PROTOCOL_CHAT, 1),
        ({"status": 501, "body": '{"error":"Not Found"}'}, "http://relay.test/api/v1", "k", True, PROTOCOL_CHAT, 1),
        ({"status": 401}, "http://up.test/v1", "bad", False, "", 1),
        ({"status": 403}, "http://up.test/v1", "bad", False, "", 1),
        ({"raises": httpx.ConnectError("boom")}, "http://down.test/v1", "k", False, "", 1),
        ({}, "", "k", False, "", 0),
        ({"status": 400, "round_trip": _IGNORED}, "http://qwen.test/v1", "k", True, PROTOCOL_CHAT, 2),
        ({"status": 400, "round_trip": _CONSUMED}, "http://up.test/v1", "k", True, PROTOCOL_RESPONSES, 2),
        ({"status": 400, "round_trip_status": 500}, "http://up.test/v1", "k", False, "", 2),
        (
            {"status": 400, "round_trip": {"output": [{"type": "message", "content": [{"type": "output_text", "text": "嗯"}]}]}},
            "http://up.test/v1",
            "k",
            False,
            "",
            2,
        ),
        ({"status": 404}, "http://relay.test/v1", "k", True, PROTOCOL_CHAT, 1),
    ],
    ids=[
        "exists-200", "exists-400", "exists-422", "exists-500",
        "missing-404", "missing-405", "missing-501",
        "auth-401", "auth-403", "unreachable", "empty-base-url",
        "drops-tool-result", "feeds-tool-result",
        "inconclusive-500", "inconclusive-text", "missing-skips-round-trip",
    ],
)
async def test_detect_api_protocol_matrix(
    monkeypatch, stub_kwargs, base_url, api_key, expected_found, expected_protocol, expected_calls
):
    captured = _stub(monkeypatch, **stub_kwargs)
    result = await detect_api_protocol(base_url=base_url, api_key=api_key, model_name="m")
    assert bool(result.found) is expected_found
    assert result.protocol == expected_protocol
    assert len(captured["calls"]) == expected_calls
    if expected_calls == 0:
        assert "url" not in captured


@pytest.mark.asyncio
async def test_probe_cannot_bill_tokens(monkeypatch):
    captured = _stub(monkeypatch)
    await detect_api_protocol(base_url="http://up.test/v1/", api_key="k", model_name="my-model")
    assert captured["url"] == "http://up.test/v1/responses"
    assert captured["json"] == {"model": "my-model"} and "input" not in captured["json"]
    assert captured["headers"]["Authorization"] == "Bearer k"


@pytest.mark.asyncio
async def test_anonymous_endpoint_sends_no_auth_header(monkeypatch):
    captured = _stub(monkeypatch)
    await detect_api_protocol(base_url="http://up.test/v1", api_key="", model_name="m")
    assert "Authorization" not in captured["headers"]


@pytest.mark.asyncio
async def test_the_round_trip_replays_a_real_tool_result(monkeypatch):
    captured = _stub(monkeypatch, status=400)
    await detect_api_protocol(base_url="http://up.test/v1", api_key="k", model_name="m")
    round_trip = captured["calls"][1]
    kinds = [item.get("type") or item.get("role") for item in round_trip["input"]]
    assert "function_call" in kinds and "function_call_output" in kinds
    assert round_trip["max_output_tokens"] <= 512


@pytest.mark.asyncio
async def test_round_trip_sends_explicit_message_type(monkeypatch):
    captured = _stub(monkeypatch)
    await detect_api_protocol(base_url="http://up.test/v1", api_key="k", model_name="m")
    history = captured["calls"][1]["input"]
    assert history[0]["type"] == "message"
    assert [item["type"] for item in history[1:]] == ["function_call", "function_call_output"]
