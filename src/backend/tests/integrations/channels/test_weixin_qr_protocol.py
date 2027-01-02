"""QR login contract against the real Weixin adapter and channel HTTP routes."""

import httpx
import pytest
from integrations.channels.adapters.weixin import WeixinAdapter
from core.foundation.infra.ephemeral import LocalEphemeralState
from tests.integrations.channels.bot_support import mock_http
from tests.integrations.channels.test_channel_desktop_relay_api import api  # noqa: F401


async def test_poll_timeout_keeps_waiting(monkeypatch):
    def respond(request):
        raise httpx.ReadTimeout("fixture timeout", request=request)

    mock_http(monkeypatch, respond)
    assert await WeixinAdapter.poll_qr_status("fixture") == {"status": "waiting"}


@pytest.mark.parametrize("token", [None, "", "   ", 123])
def test_confirmation_without_credentials_does_not_report_success(api, monkeypatch, token):
    client, _, _ = api
    ephemeral = LocalEphemeralState()
    monkeypatch.setattr("core.foundation.infra.ephemeral.get_ephemeral_state", lambda: ephemeral)

    def respond(request):
        if request.url.path.endswith("/get_bot_qrcode"):
            data = {"qrcode": "fixture-qr", "qrcode_img_content": "fixture-png"}
        else:
            data = {"status": "confirmed", "bot_token": token}
        return httpx.Response(200, json=data)

    mock_http(monkeypatch, respond)
    bind_id = client.post("/v1/channels/weixin/bind/start").json()["data"]["bind_id"]
    status = client.get(f"/v1/channels/weixin/bind/{bind_id}/status")
    assert status.status_code == 400
    assert "凭据" in status.json()["message"]
    assert client.get("/v1/channels/bots").json()["data"]["bots"] == []


@pytest.mark.parametrize("status", ["expired", "unknown"])
def test_terminal_qr_states_do_not_create_bot(api, monkeypatch, status):
    client, _, _ = api
    ephemeral = LocalEphemeralState()
    monkeypatch.setattr("core.foundation.infra.ephemeral.get_ephemeral_state", lambda: ephemeral)

    def respond(request):
        data = (
            {"qrcode": "fixture-qr", "qrcode_img_content": "fixture-png"}
            if request.url.path.endswith("/get_bot_qrcode")
            else {"status": status}
        )
        return httpx.Response(200, json=data)

    mock_http(monkeypatch, respond)
    bind_id = client.post("/v1/channels/weixin/bind/start").json()["data"]["bind_id"]
    result = client.get(f"/v1/channels/weixin/bind/{bind_id}/status")
    assert result.json()["data"]["status"] == status
    assert client.get("/v1/channels/bots").json()["data"]["bots"] == []
