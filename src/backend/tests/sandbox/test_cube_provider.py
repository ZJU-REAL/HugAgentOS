"""Behavioral regression coverage."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.sandbox import SandboxError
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


def test_factory_cube_selected(monkeypatch):
    f, *_ = _setup_cube(monkeypatch)
    p = f.get_sandbox_provider()
    assert p.name == "cube"
    assert type(p).__name__ == "SessionSandboxRouter"
    assert type(p._ordinary).__name__ == "CubeSandboxProvider"
    assert p._for("ordinary-chat") is p._ordinary


def test_cube_missing_template_raises(monkeypatch):
    f, *_ = _setup_cube(monkeypatch, CUBE_TEMPLATE="")
    with pytest.raises(SandboxError, match="CUBE_TEMPLATE"):
        f.get_sandbox_provider()


async def test_cube_managed_command_keeps_session_for_followup(monkeypatch):
    fake = _fake_sbx(stdout="hello\n", exit_code=0)
    f, asb, *_ = _setup_cube(monkeypatch, create=fake)
    r = await f.get_sandbox_provider().run_to_completion(_bash_req(script_content="echo hello"))
    assert (r.stdout, r.exit_code) == ("hello\n", 0)
    asb.create.assert_awaited_once()
    fake.kill.assert_not_awaited()


async def test_cube_nonzero_exit_captured_not_raised(monkeypatch):
    asb, _, CEE = _install_fake_e2b(monkeypatch)
    asb.create = AsyncMock(return_value=_fake_sbx(run_exc=CEE(stdout="out\n", stderr="err\n", exit_code=3)))
    f = _reload_cube(monkeypatch)
    f.reset_provider_cache()
    r = await f.get_sandbox_provider().run_to_completion(_bash_req(script_content="exit 3"))
    assert (r.exit_code, r.stdout, r.stderr) == (3, "out\n", "err\n")


async def test_cube_timeout_maps_to_timeout_error(monkeypatch):
    asb, TE, _ = _install_fake_e2b(monkeypatch)
    asb.create = AsyncMock(return_value=_fake_sbx(run_exc=TE("context deadline exceeded")))
    f = _reload_cube(monkeypatch)
    f.reset_provider_cache()
    with pytest.raises(SandboxError, match="deadline"):
        await f.get_sandbox_provider().run_to_completion(_bash_req(script_content="sleep 99", timeout=1))


async def test_cube_persistent_reuses_sandbox(monkeypatch):
    fake = _fake_sbx(sandbox_id="sbx-persist")
    f, asb, *_ = _setup_cube(monkeypatch, create=fake, connect=fake)
    p = f.get_sandbox_provider()
    await p.run_to_completion(_bash_req(session_id="chat-1"))
    await p.run_to_completion(_bash_req(session_id="chat-1"))
    assert await p.current_sandbox_id("chat-1") == "sbx-persist"
    asb.create.assert_awaited_once()
    asb.connect.assert_awaited()
    fake.kill.assert_not_awaited()


async def test_cube_second_worker_attaches_to_the_bound_sandbox(monkeypatch):
    fake = _fake_sbx(sandbox_id="sbx-shared")
    f, asb, *_ = _setup_cube(monkeypatch, create=fake, connect=fake)
    first = f.get_sandbox_provider()
    try:
        await first.run_to_completion(_bash_req(session_id="chat-1"))
        f.reset_provider_cache()
        second = f.get_sandbox_provider()
        await second.run_to_completion(_bash_req(session_id="chat-1"))
        assert await second.current_sandbox_id("chat-1") == "sbx-shared"
        asb.create.assert_awaited_once()
    finally:
        f.reset_provider_cache()


async def test_cube_current_sandbox_id_is_pure_query(monkeypatch):
    f, asb, *_ = _setup_cube(monkeypatch, create=AsyncMock(), connect=AsyncMock())
    p = f.get_sandbox_provider()
    assert await p.current_sandbox_id("unknown") is None
    assert await p.current_sandbox_id(None) is None
    asb.create.assert_not_awaited()
    asb.connect.assert_not_awaited()


async def test_cube_pool_disabled_no_prewarm(monkeypatch):
    f, asb, *_ = _setup_cube(monkeypatch, create=_fake_sbx(), CUBE_POOL_MIN_IDLE="0")
    p = f.get_sandbox_provider()
    await p.warmup()
    await p._refill_pool()
    assert asb.create.await_count == 0 and len(p._idle_pool) == 0


async def test_cube_refill_fills_to_min_idle(monkeypatch):
    f, asb, *_ = _setup_cube(
        monkeypatch, create=AsyncMock(side_effect=lambda *a, **k: _fake_sbx(sandbox_id="warm")), CUBE_POOL_MIN_IDLE="2"
    )
    p = f.get_sandbox_provider()
    await p._refill_pool()
    assert len(p._idle_pool) == 2 and asb.create.await_count == 2


@pytest.mark.parametrize(
    ("age_offset", "seed_id", "expect_warm"),
    [
        pytest.param(0, "warm-1", True, id="hits_pool_skips_cold_start"),
        pytest.param(10**9, "old", False, id="discards_aged_entry"),
    ],
)
async def test_cube_acquire_warm_pool_freshness(monkeypatch, age_offset, seed_id, expect_warm):
    fresh = _fake_sbx(sandbox_id="fresh")
    f, *_ = _setup_cube(monkeypatch, create=fresh, CUBE_POOL_MIN_IDLE="1")
    p = f.get_sandbox_provider()
    seeded = _fake_sbx(sandbox_id=seed_id)
    p._idle_pool.append((seeded, time.monotonic() - age_offset))
    got = await p._acquire_warm(None)
    if p._pool_refill_task:
        await p._pool_refill_task
    assert got is (seeded if expect_warm else fresh)
    if expect_warm:
        assert got.sandbox_id == seed_id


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


async def test_cube_create_metadata_carries_owner_tag(monkeypatch):
    f, asb, *_ = _setup_cube(monkeypatch, create=_fake_sbx(), CUBE_OWNER_TAG="hugagent-test", CUBE_POOL_MIN_IDLE="0")
    await f.get_sandbox_provider().run_to_completion(_bash_req(script_content="echo hi"))
    assert asb.create.call_args[1]["metadata"]["hugagent-owner"] == "hugagent-test"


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
