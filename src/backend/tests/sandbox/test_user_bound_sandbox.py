"""Regression tests for OpenSandbox per-user volume routing."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from tests.sandbox.provider_test_support import patch_open_settings


@pytest.mark.parametrize(
    "user_id,source,arguments",
    [
        # HugAgentOS regression: dws=true + myspace=false must still mount user credentials.
        ("user-1", "user", ("user-1",)),
        (None, "general", ()),
    ],
)
async def test_account_sessions_use_the_user_pool_and_others_a_sandbox_of_their_own(
    monkeypatch, user_id, source, arguments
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
    sources = {
        name: AsyncMock(return_value=SimpleNamespace(id=name)) for name in ("user", "general")
    }
    provider._jupyter_user_pool = SimpleNamespace(acquire=sources["user"])
    provider._create_jupyter_sandbox = sources["general"]

    session = await provider._create_session(user_id=user_id)

    assert (session.sandbox.id, session.pool_source) == (source, source)
    sources.pop(source).assert_awaited_once_with(*arguments)
    [other] = sources.values()
    other.assert_not_awaited()
