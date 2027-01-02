"""Cube provider: command results, session reuse, warm pool and orphan reconciliation."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.workspace.sandbox import SandboxError
from tests.sandbox.provider_test_support import (
    _bash_req,
    _fake_listed,
    _fake_paginator,
    _fake_sbx,
    _install_fake_e2b,
    _reload_cube,
)

pytestmark = pytest.mark.usefixtures("provider_database")


def _setup_cube(monkeypatch, *, create=None, connect=None, list_items=None, **env):
    asb, timeout_err, exit_err = _install_fake_e2b(monkeypatch)
    if create is not None:
        asb.create = create if isinstance(create, AsyncMock) else AsyncMock(return_value=create)
    if connect is not None:
        asb.connect = connect if isinstance(connect, AsyncMock) else AsyncMock(return_value=connect)
    if list_items is not None:
        asb.list = MagicMock(return_value=_fake_paginator(list_items))
    factory = _reload_cube(monkeypatch, **env)
    factory.reset_provider_cache()
    return factory, asb, timeout_err, exit_err


def test_cube_missing_template_raises(monkeypatch):
    f, *_ = _setup_cube(monkeypatch, CUBE_TEMPLATE="")
    with pytest.raises(SandboxError, match="CUBE_TEMPLATE"):
        f.get_sandbox_provider()


@pytest.mark.parametrize("ending", ["exit", "timeout"])
async def test_cube_command_failure_mapping(monkeypatch, ending):
    f, asb, timeout_err, exit_err = _setup_cube(monkeypatch)
    failures = {
        "exit": exit_err(stdout="out\n", stderr="err\n", exit_code=3),
        "timeout": timeout_err("context deadline exceeded"),
    }
    asb.create = AsyncMock(return_value=_fake_sbx(run_exc=failures[ending]))
    running = f.get_sandbox_provider().run_to_completion(_bash_req())
    if ending == "timeout":
        with pytest.raises(SandboxError, match="deadline"):
            await running
    else:
        r = await running
        assert (r.exit_code, r.stdout, r.stderr) == (3, "out\n", "err\n")


async def test_cube_session_keeps_one_sandbox_across_commands_and_workers(monkeypatch):
    fake = _fake_sbx(sandbox_id="sbx-shared", stdout="hello\n")
    f, asb, *_ = _setup_cube(
        monkeypatch, create=fake, connect=fake, CUBE_OWNER_TAG="hugagent-test"
    )
    try:
        first = f.get_sandbox_provider()
        assert await first.current_sandbox_id("chat-1") is None
        asb.create.assert_not_awaited()
        r = await first.run_to_completion(_bash_req(session_id="chat-1"))
        assert (r.stdout, r.exit_code) == ("hello\n", 0)
        await first.run_to_completion(_bash_req(session_id="chat-1"))
        f.reset_provider_cache()
        second = f.get_sandbox_provider()
        await second.run_to_completion(_bash_req(session_id="chat-1"))
        assert await second.current_sandbox_id("chat-1") == "sbx-shared"
    finally:
        f.reset_provider_cache()
    asb.create.assert_awaited_once()
    assert asb.create.call_args[1]["metadata"]["hugagent-owner"] == "hugagent-test"
    fake.kill.assert_not_awaited()


@pytest.mark.parametrize(
    ("age_offset", "expected"),
    [
        pytest.param(0, "seeded", id="hits_pool_skips_cold_start"),
        pytest.param(10**9, "fresh", id="discards_aged_entry"),
    ],
)
async def test_cube_acquire_warm_pool_freshness(monkeypatch, age_offset, expected):
    f, *_ = _setup_cube(monkeypatch, create=_fake_sbx(sandbox_id="fresh"), CUBE_POOL_MIN_IDLE="1")
    p = f.get_sandbox_provider()
    p._idle_pool.append((_fake_sbx(sandbox_id="seeded"), time.monotonic() - age_offset))
    got = await p._acquire_warm(None)
    if p._pool_refill_task:
        await p._pool_refill_task
    assert got.sandbox_id == expected


async def test_cube_reap_returns_count_and_maintains_pool(monkeypatch):
    f, *_ = _setup_cube(
        monkeypatch,
        create=AsyncMock(side_effect=lambda *a, **k: _fake_sbx(sandbox_id="warm")),
        connect=_fake_sbx(),
        CUBE_POOL_MIN_IDLE="1",
    )
    p = f.get_sandbox_provider()
    n = await p.reap_idle_sessions()
    if p._pool_refill_task:
        await p._pool_refill_task
    assert (n, len(p._idle_pool)) == (0, 1)


async def test_cube_reconcile_skipped_without_owner_tag(monkeypatch):
    f, asb, *_ = _setup_cube(monkeypatch, list_items=[_fake_listed("x", "backend")])
    assert await f.get_sandbox_provider()._reconcile_orphans() == 0
    asb.list.assert_not_called()


async def test_cube_reconcile_kills_only_own_orphans(monkeypatch):
    listed = [
        _fake_listed("orphan-1", "hugagent-test"),
        _fake_listed("known-1", "hugagent-test"),
        _fake_listed("other-1", "hugagent-test"),
    ]
    f, asb, *_ = _setup_cube(
        monkeypatch,
        list_items=listed,
        connect=_fake_sbx(sandbox_id="orphan-1"),
        CUBE_OWNER_TAG="hugagent-test",
    )
    p = f.get_sandbox_provider()
    p._idle_pool.append((_fake_sbx(sandbox_id="known-1"), time.monotonic()))
    assert await p._reconcile_orphans() == 1
    asb.connect.assert_awaited_once()
    assert asb.connect.await_args.args[0] == "orphan-1"
