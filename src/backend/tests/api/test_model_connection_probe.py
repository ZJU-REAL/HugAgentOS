"""Regression tests for model-provider connectivity probes."""

import pytest
from api.routes.v1 import models


@pytest.mark.asyncio
async def test_non_v1_base_url_is_used_as_entered(monkeypatch):
    """Vendors served under /v4 (Zhipu, z.ai) must not get '/v1' spliced in."""
    urls = []

    async def fake_http_ping(url, headers, payload, timeout=15):
        urls.append(url)
        return {"success": True, "latency_ms": 1, "error": None}

    monkeypatch.setattr(models, "_http_ping", fake_http_ping)

    result = await models._test_connection(
        "openai_compatible",
        "chat",
        "https://api.z.ai/api/paas/v4",
        "test-key",
        "glm-4.6",
    )

    assert result["success"] is True
    assert urls == ["https://api.z.ai/api/paas/v4/chat/completions"]
