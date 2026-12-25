"""Direct execd routing, exercised through real SDK HTTP clients instead of endpoint attributes."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from opensandbox.adapters.factory import AdapterFactory
from opensandbox.config import ConnectionConfig
from opensandbox.models.sandboxes import SandboxEndpoint

import core.sandbox.providers.opensandbox.creation as creation
from core.sandbox.providers.opensandbox.provider import OpenSandboxProvider


@pytest.fixture
def requests():
    return []


@pytest.fixture
def box(requests):
    def respond(request):
        requests.append(request)
        if "/command/status/" in request.url.path:
            return httpx.Response(200, json={"id": "cmd", "running": False, "exit_code": 0})
        if request.url.path.endswith("/logs"):
            headers = {"EXECD-COMMANDS-TAIL-CURSOR": "4"}
            return httpx.Response(200, text="done", headers=headers)
        return httpx.Response(200, text="ok")

    factory = AdapterFactory(
        ConnectionConfig(
            domain="http://controller:8080",
            transport=httpx.MockTransport(respond),
            headers={"X-Test-Identity": "preserved"},
        )
    )
    endpoint = SandboxEndpoint(
        endpoint="controller:8080/sandboxes/test/proxy/44772",
        headers={"X-Test-Endpoint": "preserved"},
    )
    box = SimpleNamespace(
        id="test",
        commands=factory.create_command_service(endpoint),
        files=factory.create_filesystem_service(endpoint),
        _health_service=factory.create_health_service(endpoint),
        _metrics_service=factory.create_metrics_service(endpoint),
        _isolated_service=getattr(factory, "create_isolated_session_service", lambda ep: None)(
            endpoint
        ),
    )
    box._command_service, box._filesystem_service = box.commands, box.files
    return box


@pytest.fixture
def provider():
    provider = OpenSandboxProvider.__new__(OpenSandboxProvider)
    provider._probe_direct_execd = AsyncMock(return_value=True)
    return provider


async def test_every_route_uses_direct_http_with_existing_headers(provider, box, requests):
    assert await provider._repoint_execd_direct(box) is True
    status = await box.commands.get_command_status("cmd")
    logs = await box.commands.get_background_command_logs("cmd", cursor=0)
    await box.files.read_file("/workspace/test.txt")
    await box.commands.interrupt("cmd")
    await box._health_service.ping("test")
    assert (status.running, logs.content) == (False, "done")
    assert len(requests) == 5
    for request in requests:
        assert request.url.host == "sandbox-test"
        assert "/proxy/" not in request.url.path
        assert request.headers["X-Test-Identity"] == "preserved"
        assert request.headers["X-Test-Endpoint"] == "preserved"


@pytest.mark.parametrize("reason", ["sdk-layout", "missing-endpoint", "disabled", "unreachable"])
async def test_every_route_stays_on_the_proxy(provider, box, requests, monkeypatch, reason):
    # A partial switch would send commands and files down different paths.
    original = box.commands.execd_endpoint.endpoint
    if reason == "sdk-layout":
        box._health_service._client = object()
    elif reason == "missing-endpoint":
        del box._health_service.execd_endpoint
    elif reason == "disabled":
        disabled = SimpleNamespace(opensandbox_direct_execd_enabled=False)
        monkeypatch.setattr(creation, "settings", SimpleNamespace(sandbox=disabled))
    else:
        provider._probe_direct_execd.return_value = False
    assert await provider._repoint_execd_direct(box) is False
    assert provider._probe_direct_execd.await_count == (reason != "disabled")
    assert box.commands.execd_endpoint.endpoint == original
    await box.commands.get_command_status("cmd")
    assert requests[-1].url.host == "controller"
