"""Creation and startup adoption must never deliver the same sandbox twice."""

import asyncio
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from opensandbox import Sandbox

import core.workspace.sandbox.sessions.registry as session_registry
from core.workspace.sandbox.errors import SandboxConnectError
from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from core.workspace.sandbox.providers.opensandbox.instances.creation import pool_metadata
from tests.sandbox.provider_test_support import controller_config


def creator():
    p = OpenSandboxProvider.__new__(OpenSandboxProvider)
    p._make_config = controller_config
    p._session_expiry_s = lambda: 3600
    p._image = "image"
    p._additional_workspace_mounts = AsyncMock(return_value=([], {}))
    p._repoint_execd_direct = AsyncMock()
    p._jupyter_user_pool = SimpleNamespace(adopt=AsyncMock(return_value=True))
    return p


def test_adopter_skips_container_while_creator_is_still_delivering_it(monkeypatch):
    a, b = creator(), creator()
    manager = SimpleNamespace(kill_sandbox=AsyncMock())
    sandbox = SimpleNamespace(id="new", close=AsyncMock(), kill=AsyncMock())

    async def create(*args, **kwargs):
        info = SimpleNamespace(
            id="new", status=SimpleNamespace(state="Running"), metadata=kwargs["metadata"]
        )
        await b._classify_and_adopt(manager, info, defaultdict(int))
        return sandbox

    monkeypatch.setattr(Sandbox, "create", create)
    monkeypatch.setattr(Sandbox, "connect", AsyncMock(return_value=sandbox))
    asyncio.run(a._create_jupyter_sandbox(user_id="u1"))
    b._jupyter_user_pool.adopt.assert_not_awaited()
    manager.kill_sandbox.assert_not_awaited()


def test_creator_refuses_delivery_when_tracking_ownership_is_elsewhere(monkeypatch):
    a = creator()
    a._track_sandbox = AsyncMock(return_value=False)
    monkeypatch.setattr(Sandbox, "create", AsyncMock(return_value=SimpleNamespace(id="new")))
    with pytest.raises(SandboxConnectError, match="ownership"):
        asyncio.run(a._create_jupyter_sandbox(user_id="api_ak_test"))


OWN = {"hugagent-owner": "backend"}
JUPYTER = pool_metadata("jupyter", user_id="u1")


@pytest.mark.parametrize(
    "state,metadata,held_by,connect_error,outcome",
    [
        pytest.param("Running", JUPYTER, None, None, "adopted_jupyter", id="orphan"),
        pytest.param("Running", JUPYTER, "session", None, "skipped_bound", id="bound"),
        pytest.param("Running", JUPYTER, None, TimeoutError("busy"), None, id="connect-timeout"),
        pytest.param(
            "Running", pool_metadata("light"), None, None, "killed_invalid", id="retired-light-pool"
        ),
        # Without a pool kind the running case enters the invalid-metadata cleanup branch.
        pytest.param("Running", OWN, "worker", None, None, id="tracked-elsewhere"),
        pytest.param("Stopped", OWN, "worker", None, None, id="stopped-tracked-elsewhere"),
        pytest.param("Stopped", OWN, "session", None, None, id="stopped-bound"),
        pytest.param("Stopped", {}, None, None, None, id="another-client"),
    ],
)
async def test_startup_classification(monkeypatch, state, metadata, held_by, connect_error, outcome):
    b = creator()
    manager = SimpleNamespace(kill_sandbox=AsyncMock())
    info = SimpleNamespace(id="box", status=SimpleNamespace(state=state), metadata=metadata)
    connect = AsyncMock(side_effect=connect_error, return_value=SimpleNamespace(id="box"))
    monkeypatch.setattr(Sandbox, "connect", connect)
    stats = defaultdict(int)

    if held_by == "session":
        await session_registry.remember("active-chat", "box")
    elif held_by == "worker":
        assert await session_registry.track("box", "other-worker")
    await b._classify_and_adopt(manager, info, stats)
    assert dict(stats) == ({outcome: 1} if outcome else {})
    assert manager.kill_sandbox.await_count == (outcome == "killed_invalid")
    assert b._jupyter_user_pool.adopt.await_count == (outcome == "adopted_jupyter")
