"""沙箱测试的共用前置。"""

import pytest
from core.foundation.infra.ephemeral import LocalEphemeralState
import core.workspace.sandbox.sessions.registry as session_registry
from tests.db_support import share_factory


@pytest.fixture(autouse=True)
def sandbox_session_store(monkeypatch):
    """会话↔容器的登记走进程内那份 TTL keyspace，单测不去连 Redis；用例可拿它当"另一个进程"看。"""
    monkeypatch.setenv("CUBE_OWNER_TAG", "")
    store = LocalEphemeralState()
    monkeypatch.setattr(session_registry, "get_ephemeral_state", lambda: store)
    # Creation admission shares the same store. Its inventory defaults to an empty
    # controller so tests that fake ``Sandbox.create`` never reach a real one.
    import core.workspace.sandbox.providers.opensandbox.capacity.admission as admission
    import core.workspace.sandbox.providers.opensandbox.capacity.ledger as ledger

    monkeypatch.setattr(admission, "get_ephemeral_state", lambda: store)
    monkeypatch.setattr(ledger, "get_ephemeral_state", lambda: store)
    monkeypatch.setattr(admission, "_ADMISSIONS", {})

    async def empty_inventory(self):
        return {}

    monkeypatch.setattr(admission.SandboxAdmission, "_inventory", empty_inventory)
    return store


@pytest.fixture
def provider_database(db_session, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    sessions = sessionmaker(bind=db_session.get_bind())
    share_factory(monkeypatch, sessions)
    return sessions
