"""Cloud model references are non-secret, account-bound, and refreshed per request."""
from features.desktop.bridge import identity as bridge_identity

import json
import pytest
import httpx
from features.desktop.bridge import model_credentials as credentials
from core.capabilities.reference import profile_id
from core.foundation.harness.capability_errors import CloudUnavailable
from tests.features.desktop.capabilities._cloud_identity import signed_token


def token(subject, device="device-a", nonce="one"):
    return signed_token(u=subject, d=device, n=nonce)


@pytest.fixture
def state(monkeypatch, caps_root):
    value = {
        "cloud_base": "https://cloud.example",
        "token": token("alice"),
        "expires_at": 9999999999,
        "device_id": "device-a",
    }
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "test-only")
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: dict(value))
    return value


def provider(state):
    return {
        "provider_id": "p1",
        "base_url": state["cloud_base"] + "/api/v1/desktop/capability/gateway/models/p1",
        "api_key": state["token"],
    }


def test_import_never_keeps_cloud_bearer(state):
    source = {"providers": [provider(state)]}
    clean = credentials.sanitize_import(source)
    assert state["token"] not in json.dumps(clean)
    assert clean["providers"][0]["api_key"] == "desktop-capability:" + profile_id(
        state["cloud_base"], "alice"
    )
    assert source["providers"][0]["api_key"] == state["token"]


@pytest.mark.asyncio
async def test_transport_never_sends_bearer_to_other_destination(state):
    p = credentials.sanitize_import({"providers": [provider(state)]})["providers"][0]
    hook, _ = credentials.request_hook(p["api_key"], p["base_url"])
    request = httpx.Request("POST", "https://unrelated.example/chat/completions")
    with pytest.raises(CloudUnavailable):
        await hook(request)
    assert "authorization" not in request.headers


def test_cloud_token_cannot_be_imported_as_arbitrary_provider(state):
    p = provider(state)
    p["base_url"] = "https://unrelated.example/v1"
    with pytest.raises(ValueError):
        credentials.sanitize_import({"providers": [p]})
