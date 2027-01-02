"""OpenSandbox controller address handling."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import core.workspace.sandbox.providers.opensandbox.connection as connection
import core.workspace.sandbox.providers.opensandbox.provider as osp

pytestmark = pytest.mark.usefixtures("provider_database")


@pytest.mark.parametrize("domain,expected", [
    ("127.0.0.1:46074", "http://127.0.0.1:46074"),
    ("http://controller:8080/", "http://controller:8080"),
    ("https://controller.example/prefix/", "https://controller.example/prefix"),
])
async def test_controller_url_shared_by_sdk_health_and_renew(monkeypatch, domain, expected):
    original = osp.settings.sandbox
    class Config:
        opensandbox_domain = domain
        def __getattr__(self, key):
            return getattr(original, key)
    for module in (osp, connection):
        monkeypatch.setattr(module, "settings", SimpleNamespace(sandbox=Config()))
    p = osp.OpenSandboxProvider()
    client = SimpleNamespace(
        post=AsyncMock(return_value=SimpleNamespace(status_code=200)),
        get=AsyncMock(return_value=SimpleNamespace(status_code=200)),
    )
    p._controller._client = client
    p._session_expiry_s = lambda: 600
    await p._renew(osp.SandboxSessionRecord(sandbox=SimpleNamespace(id="recovered")))
    assert await p.health()
    config = p._make_config()
    assert config.get_base_url() == expected + "/v1"
    # Endpoints resolve through the authenticated server proxy.
    assert config.use_server_proxy is True
    assert client.post.call_args.args[0] == expected + "/v1/sandboxes/recovered/renew-expiration"
    assert client.get.call_args.args[0] == expected + "/health"
