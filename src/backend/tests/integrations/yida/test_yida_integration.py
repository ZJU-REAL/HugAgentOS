"""Yida OAuth state transitions and plugin registration."""
import time
from unittest.mock import AsyncMock

import pytest
from core.foundation.infra.ephemeral import LocalEphemeralState
from core.workspace.sandbox.processes.completion import CompletionMixin
from integrations.yida import service
from integrations.yida.execution import _NO_WS_MARKER
from tests.integrations.conftest import assert_plugin_installable


@pytest.fixture
def oauth(monkeypatch):
    store = LocalEphemeralState()
    monkeypatch.setattr(service, "get_ephemeral_state", lambda: store)
    instance = service.YidaService()
    execute = AsyncMock()
    monkeypatch.setattr(instance, "_run", execute)
    return instance, execute


async def test_device_login_reports_connected_only_after_verified_poll(oauth):
    instance, execute = oauth
    execute.side_effect = [
        {"status": "device_code_issued", "verification_url": "https://login.example/verify",
         "expires_at": (time.time() + 60) * 1000},
        {"status": "device_timeout"},
        {"status": "connected", "corp_id": "selected-org"},
    ]
    start = await instance.start_login("user")
    assert start["qr_data_uri"].startswith("data:image/")
    assert await instance.poll_login("user") == start
    assert await instance.poll_login("user") == {"status": "connected", "corp_id": "selected-org"}
    assert await service._pending("user") is None


async def test_probe_distinguishes_unavailability_from_revocation(oauth):
    instance, execute = oauth
    execute.side_effect = [
        {"status": "unavailable"}, {"status": "connected", "corp_id": "selected-org"},
        {"status": "reauthorization_required"},
    ]
    unavailable = await instance.probe_status("user")
    assert unavailable["status"] == "connected" and unavailable["error"]
    assert (await instance.probe_status("user"))["status"] == "reauthorization_required"


async def test_expired_or_rejected_device_authorization_can_restart(oauth):
    instance, execute = oauth
    execute.side_effect = [
        {"status": "device_code_issued", "verification_url": "https://login.example/verify",
         "expires_at": (time.time() + 60) * 1000},
        {"status": "device_access_denied"},
        {"status": "device_code_issued", "verification_url": "https://login.example/new",
         "expires_at": (time.time() + 60) * 1000},
    ]
    assert (await instance.start_login("user"))["status"] == "pending"
    assert (await instance.poll_login("user"))["status"] == "error"
    assert await service._pending("user") is None
    assert (await instance.start_login("user"))["qr_url"] == "https://login.example/new"


async def test_yida_run_in_sandbox_heals_stale_sandbox(monkeypatch, oauth):
    import core.workspace.sandbox.factory as factory
    from integrations.yida import execution

    calls = {"exec": 0, "closed": []}

    class FakeProvider(CompletionMixin):
        async def start_process(self, req, yield_time_ms=10000):
            calls["exec"] += 1
            assert req.session_id == "yida-connect-u1"
            stdout, code = (_NO_WS_MARKER, 97) if calls["exec"] == 1 else (
                '{"status":"disconnected"}', 0,
            )
            return dict(status="exited", session_id=None, stdout=stdout, stderr="",
                        exit_code=code, execution_time_ms=1)

        async def close_session(self, session_id):
            calls["closed"].append(session_id)

    monkeypatch.setattr(factory, "get_sandbox_provider", lambda: FakeProvider())
    assert await execution.run_oauth("u1", "status", timeout=5) == {"status": "disconnected"}
    assert calls == {"exec": 2, "closed": ["yida-connect-u1"]}


def test_yida_plugin_installable(db):
    skill = assert_plugin_installable(db, "yida", connection="yida", skills_count=1, check_installed_detail=False)
    assert "宜搭" in (skill.description or "")
    extra = skill.extra_files or {}
    assert len(extra) > 100 and any("subskills/yida-app/" in key for key in extra)
