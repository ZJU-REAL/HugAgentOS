from types import SimpleNamespace
from unittest.mock import AsyncMock

import personal_agent.computer.sandbox as module


def provider_with(**sandboxes):
    provider = module.PersonalSandboxProvider.__new__(module.PersonalSandboxProvider)
    provider._init_session_locks()
    provider._sessions = {ident: SimpleNamespace(sandbox=sandbox) for ident, sandbox in sandboxes.items()}
    provider._alive_at = {}
    return provider


async def test_unbound_computer_clients_are_closed_and_forgotten():
    gone, kept = SimpleNamespace(close=AsyncMock()), SimpleNamespace(close=AsyncMock())
    provider = provider_with(pa_box_gone=gone, pa_box_kept=kept)
    provider._alive_at = {"pa_box_gone": 1.0, "pa_box_kept": 1.0}

    assert await provider.forget_unbound_sessions(iter(["pa_box_kept"])) == 1

    gone.close.assert_awaited_once()
    kept.close.assert_not_awaited()
    assert list(provider._sessions) == ["pa_box_kept"]
    assert list(provider._alive_at) == ["pa_box_kept"]


async def test_client_cached_after_the_bindings_read_is_left_alone(monkeypatch):
    old, new = SimpleNamespace(close=AsyncMock()), SimpleNamespace(close=AsyncMock())
    provider = provider_with(pa_box_old=old)
    monkeypatch.setattr(module, "_provider", provider)

    candidates = module.cached_computer_ids()
    # A computer bound and first used between the snapshot and the bindings read.
    provider._sessions["pa_box_new"] = SimpleNamespace(sandbox=new)

    assert await module.forget_unbound_computers(iter([]), candidates) == 1
    old.close.assert_awaited_once()
    new.close.assert_not_awaited()
    assert list(provider._sessions) == ["pa_box_new"]
