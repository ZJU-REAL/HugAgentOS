"""Shared fixtures: an isolated capability root and an isolated SQLite index."""

from __future__ import annotations

import pytest
from api.routes.v1.catalog import router as catalog_router
from core.foundation.db.engine import Base
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import device_catalog, skill_account, skill_candidates
from tests._capability_index import bind_capability_index
from tests.db_support import file_engine, session_factory, share_factory
from tests.features.desktop.capabilities._cloud_identity import CLOUD_BASE, CLOUD_USER, cloud_token
from tests.http_support import make_api_client


@pytest.fixture
def caps_root(tmp_path, monkeypatch):
    root = tmp_path / "caps"
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(root))
    return root


@pytest.fixture
def index_db(tmp_path, monkeypatch):
    engine, factory = bind_capability_index(tmp_path, monkeypatch)
    yield factory
    engine.dispose()


@pytest.fixture
def isolated_local_skills(monkeypatch):
    """Disable cloud account profile and builtin skills for pure local capability tests."""
    monkeypatch.setattr(skill_account, "current_account_profile", lambda: None)
    monkeypatch.setattr(skill_candidates, "builtin_candidates", lambda: [])


@pytest.fixture
def hybrid_catalog_client(tmp_path, index_db, caps_root, monkeypatch):
    from core.capabilities.catalog.public_catalog import invalidate_runtime_catalog_cache

    monkeypatch.setattr(
        bridge_identity,
        "get_state",
        lambda: {"cloud_base": CLOUD_BASE, "token": cloud_token(CLOUD_USER)},
    )
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    monkeypatch.setattr("features.desktop.capabilities.skill_account.current_local_user_id", lambda: CLOUD_USER)
    # 云端下发的连接器与本次断言无关，固定成空，避免依赖清单缓存。
    monkeypatch.setattr(device_catalog, "_managed_connectors", lambda: [])

    engine = file_engine(tmp_path / "app.db")
    session = session_factory(engine)()
    invalidate_runtime_catalog_cache()
    yield make_api_client(catalog_router, db_session=session, user=CLOUD_USER, monkeypatch=monkeypatch)
    session.close()
    engine.dispose()
    invalidate_runtime_catalog_cache()


@pytest.fixture
def client(tmp_path, index_db, caps_root, monkeypatch):
    """Isolated local desktop API, including the catalog tables refreshed by installs."""
    from features.desktop.api.desktop_capabilities import router as desktop_router

    Base.metadata.create_all(index_db.kw["bind"])
    share_factory(monkeypatch, index_db)
    monkeypatch.setattr("core.capabilities.mcp.configured_servers.SessionLocal", index_db)
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(tmp_path / "workspace" / "skills"))
    monkeypatch.setattr("features.desktop.auth.bridge.bridge_enabled", lambda: True)
    monkeypatch.setattr(skill_account, "current_local_user_id", lambda: "local-u1")
    bridge_identity.reset_for_tests()
    yield make_api_client(desktop_router, user="local-u1")
    bridge_identity.reset_for_tests()
