"""Every sandbox's command service has a token of its own, and nothing else learns it."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import opensandbox
import pytest
from opensandbox.config import ConnectionConfig

from core.workspace.sandbox.constants import ADMISSION_TOKEN_KEY, EXECD_TOKEN_ENV, EXECD_TOKEN_HEADER
from core.workspace.sandbox.errors import SandboxConnectError
from core.workspace.sandbox.ownership import as_user
from core.workspace.sandbox.providers.opensandbox import execd as access
from core.workspace.sandbox.providers.opensandbox.commands import CommandsMixin
from core.workspace.sandbox.providers.opensandbox.connection import Controller
from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider

_KEY = "k" * 64


def _config(key=_KEY):
    return ConnectionConfig(domain="http://controller:8080", api_key=key, headers={"X-Kept": "1"})


def _token(admission, key=_KEY):
    config = _config(key)
    env = access.authorize(config, {ADMISSION_TOKEN_KEY: admission})
    assert config.headers["X-Kept"] == "1"
    assert config.headers[EXECD_TOKEN_HEADER] == env[EXECD_TOKEN_ENV]
    return env[EXECD_TOKEN_ENV]


@pytest.fixture(autouse=True)
def _fresh_cache():
    access._admissions.clear()
    yield
    access._admissions.clear()


def test_token_is_stable_per_sandbox_and_different_for_every_other_one():
    assert _token("a") == _token("a")
    assert len({_token("a"), _token("b"), _token("a", "z" * 64)}) == 3
    assert "a" * 32 not in _token("a" * 32) and _KEY not in _token("a")


def test_no_controller_key_means_no_sandbox_rather_than_an_open_one():
    with pytest.raises(SandboxConnectError, match="OPENSANDBOX_API_KEY"):
        access.authorize(_config(key=None), {ADMISSION_TOKEN_KEY: "a"})


def test_created_sandbox_and_its_client_share_the_token(monkeypatch):
    create = AsyncMock(return_value=SimpleNamespace(id="box"))
    monkeypatch.setattr(opensandbox.Sandbox, "create", create)
    provider = OpenSandboxProvider.__new__(OpenSandboxProvider)
    provider._make_config = _config
    provider._image, provider._ttl_s = "runtime:test", 3600
    provider._repoint_execd_direct = AsyncMock()

    async def both():
        for snapshot in (None, "snapshot-1"):
            await provider._create_jupyter_sandbox(user_id="api_ak_test", from_snapshot_id=snapshot)

    asyncio.run(both())
    seen = set()
    for call in create.await_args_list:
        token = call.kwargs["env"][EXECD_TOKEN_ENV]
        assert call.kwargs["connection_config"].headers[EXECD_TOKEN_HEADER] == token
        assert token == _token(call.kwargs["metadata"][ADMISSION_TOKEN_KEY])
        assert token not in str(call.kwargs["metadata"])
        assert call.kwargs["env"]["EXECD_API_GRACE_SHUTDOWN"] == "0s"
        seen.add(token)
    assert len(seen) == 2


def _controller(monkeypatch, metadata):
    manager = SimpleNamespace(
        get_sandbox_info=AsyncMock(return_value=SimpleNamespace(metadata=metadata)), close=AsyncMock()
    )
    monkeypatch.setattr(opensandbox.SandboxManager, "create", AsyncMock(return_value=manager))
    monkeypatch.setattr(opensandbox.Sandbox, "connect", AsyncMock(return_value="connected"))
    return manager


def test_another_worker_derives_the_same_token_and_reads_the_controller_once(monkeypatch):
    manager = _controller(monkeypatch, {ADMISSION_TOKEN_KEY: "a"})

    async def attach_twice():
        for _ in range(2):
            config = _config()
            assert await access.connect("box", config, skip_health_check=True) == "connected"
            assert config.headers[EXECD_TOKEN_HEADER] == _token("a")

    asyncio.run(attach_twice())
    assert manager.get_sandbox_info.await_count == 1
    assert manager.close.await_count == 1


def test_sandbox_from_outside_the_ledger_connects_without_a_token(monkeypatch):
    _controller(monkeypatch, None)
    config = _config()
    asyncio.run(access.connect("box", config))
    assert EXECD_TOKEN_HEADER not in config.headers


def test_missing_sandbox_error_reaches_the_caller(monkeypatch):
    manager = _controller(monkeypatch, {})
    manager.get_sandbox_info.side_effect = LookupError("gone")
    with pytest.raises(LookupError):
        asyncio.run(access.connect("box", _config()))
    assert manager.close.await_count == 1


def test_user_commands_never_inherit_the_token():
    assert as_user().envs == {EXECD_TOKEN_ENV: ""}
    assert as_user(envs={"A": "1", EXECD_TOKEN_ENV: "leak"}).envs == {"A": "1", EXECD_TOKEN_ENV: ""}


def test_worker_port_inside_the_sandbox_does_not_receive_the_token():
    config = _config()
    access.authorize(config, {ADMISSION_TOKEN_KEY: "a"})
    target = SimpleNamespace(endpoint="controller:8080/v1/sandboxes/box/proxy/9000", headers={})
    sandbox = SimpleNamespace(connection_config=config, get_endpoint=AsyncMock(return_value=target))
    provider = SimpleNamespace(
        name="opensandbox", _service_loop=None,
        _get_or_create_session=AsyncMock(return_value=SimpleNamespace(sandbox=sandbox)),
    )
    _, headers = asyncio.run(CommandsMixin.service_endpoint(provider, "chat", "owner", 9000))
    assert headers["X-Kept"] == "1" and EXECD_TOKEN_HEADER not in headers


def test_reachability_probe_does_not_send_the_controller_key_into_a_sandbox():
    seen = []

    def respond(request):
        seen.append(request)
        return httpx.Response(401)

    provider = OpenSandboxProvider.__new__(OpenSandboxProvider)
    provider._controller = Controller("controller:8080", _KEY, 5)
    provider._controller._client = httpx.AsyncClient(
        transport=httpx.MockTransport(respond), headers={"OPEN-SANDBOX-API-KEY": _KEY}
    )
    assert asyncio.run(provider._probe_direct_execd("sandbox-box:44772")) is True
    assert _KEY not in str(seen[0].headers)
