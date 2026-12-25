"""Regression tests for OpenSandbox per-user volume routing."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from tests.sandbox.provider_test_support import patch_open_settings


@pytest.mark.parametrize(
    "user_id,source,pool_key",
    [
        # HugAgentOS regression: dws=true + myspace=false must still mount user credentials.
        ("user-1", "user", "user-1"),
        (None, "general", "jupyter"),
    ],
)
async def test_account_sessions_use_the_user_pool_and_others_the_general_pool(
    monkeypatch, user_id, source, pool_key
):
    settings = SimpleNamespace(
        dws_creds_bind_mount_enabled=True,
        lark_creds_bind_mount_enabled=False,
        email_creds_bind_mount_enabled=False,
        yida_creds_bind_mount_enabled=False,
        opensandbox_host_storage_path="",
    )
    patch_open_settings(monkeypatch, SimpleNamespace(sandbox=settings))
    provider = OpenSandboxProvider.__new__(OpenSandboxProvider)
    pools = {
        name: SimpleNamespace(acquire=AsyncMock(return_value=SimpleNamespace(id=name)))
        for name in ("user", "general")
    }
    provider._jupyter_user_pool, provider._pool = pools["user"], pools["general"]

    session = await provider._create_session(user_id=user_id)

    assert (session.sandbox.id, session.pool_source) == (source, source)
    pools.pop(source).acquire.assert_awaited_once_with(pool_key)
    [other] = pools.values()
    other.acquire.assert_not_awaited()
