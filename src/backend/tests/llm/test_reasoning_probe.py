"""Effort discovery must distinguish declarations, rejection and unknown transport errors."""
import httpx
import pytest
from core.models.providers.reasoning_probe import discover_reasoning_efforts


async def _discover():
    return await discover_reasoning_efforts(
        base_url="http://model.test/v1",
        api_key="secret",
        model_name="vision",
        provider="openai_compatible",
        api_protocol="responses",
    )


@pytest.mark.asyncio
async def test_probe_reads_explicit_supported_levels_from_error(mock_httpx_transport):
    def reply(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "vision"}]})
        return httpx.Response(
            400,
            json={"error": {"message": "Invalid reasoning effort for vision: medium, should be int within [1,100] or ['low', 'high', 'xhigh', 'max']"}},
        )

    mock_httpx_transport(reply)
    result = await _discover()
    assert [level["key"] for level in result["levels"]] == ["low", "high", "xhigh", "max"]
    assert result["default"] == "high"
    assert result["numeric_range"] == [1, 100]
    assert result["source"] == "validation_error"


@pytest.mark.asyncio
async def test_probe_does_not_guess_when_authentication_fails(mock_httpx_transport):
    mock_httpx_transport(lambda request: httpx.Response(401, json={"error": "unauthorized"}))
    result = await _discover()
    assert result["levels"] == []
    assert result["source"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("numeric_only", [True, False])
async def test_probe_preserves_range_and_marks_partial_results(mock_httpx_transport, numeric_only):
    def reply(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        if numeric_only:
            return httpx.Response(400, json={"error": {"message": "reasoning effort must be int within [1,100]"}})
        if request.read().decode().find("medium") >= 0:
            return httpx.Response(200, text='data: {"type":"response.completed"}')
        return httpx.Response(429, text="rate limited")

    mock_httpx_transport(reply)
    result = await _discover()
    if numeric_only:
        assert result["numeric_range"] == [1, 100] and result["levels"] == []
    else:
        assert result["complete"] is False and result["levels"] == [{"key": "medium", "value": "medium"}]
