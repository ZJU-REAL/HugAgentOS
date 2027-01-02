"""A capability change committed by one worker reaches every worker's caches on the next lookup."""
import pytest
from sqlalchemy.orm import sessionmaker

from core.foundation.db.revisions.capability_revision import read_revision
from core.foundation.db.models import AdminMcpServer
from tests.db_support import share_factory


@pytest.fixture
def factory(db_session, monkeypatch):
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr("core.capabilities.mcp.configured_servers.SessionLocal", factory)
    share_factory(monkeypatch, factory)
    monkeypatch.setattr("core.foundation.db.revisions.capability_revision._CHECK_INTERVAL_S", 0.0)
    return factory


def _server(server_id, **kw):
    return AdminMcpServer(server_id=server_id, display_name=server_id, transport="streamable_http",
                          url="https://example.org/mcp", is_enabled=True, **kw)


def test_orm_writes_bump_the_revision(factory):
    with factory() as db:
        before = read_revision(db)
        db.add(_server("rev_a"))
        db.commit()
        after_insert = read_revision(db)
        assert after_insert and after_insert != before

        db.get(AdminMcpServer, "rev_a").display_name = "renamed"
        db.commit()
        after_update = read_revision(db)
        assert after_update != after_insert

        db.query(AdminMcpServer).filter(AdminMcpServer.server_id == "rev_a").delete()
        db.commit()
        assert read_revision(db) != after_update


def test_unrelated_writes_leave_the_revision_alone(factory):
    from core.foundation.db.models import ContentBlock

    with factory() as db:
        db.add(_server("rev_b"))
        db.commit()
        revision = read_revision(db)
        db.add(ContentBlock(id="unrelated", payload={}))
        db.commit()
        assert read_revision(db) == revision


def test_second_worker_sees_a_change_without_waiting_for_the_ttl(factory):
    from core.capabilities.mcp.configured_servers import McpServerConfigService

    worker_a, worker_b = McpServerConfigService(), McpServerConfigService()
    with factory() as db:
        db.add(_server("rev_c"))
        db.commit()
    assert "rev_c" in worker_b.get_all_servers()

    # Worker A disables it; worker B never had its cache invalidated directly.
    with factory() as db:
        db.get(AdminMcpServer, "rev_c").is_enabled = False
        db.commit()
    worker_a.invalidate_cache()
    assert "rev_c" not in worker_a.get_all_servers()
    assert "rev_c" not in worker_b.get_all_servers()


def test_toggle_saved_by_another_worker_applies_at_once(factory):
    from core.capabilities.catalog import resolver
    from core.capabilities.catalog.overrides import CatalogService
    from core.foundation.db.models import AdminSkill
    from core.foundation.db.models.identity import UserShadow

    with factory() as db:
        db.add(UserShadow(user_id="rev-user", user_center_id="rev-user", username="rev-user"))
        db.add(AdminSkill(skill_id="rev-toggle", skill_content="---\nname: x\n---\n", display_name="x",
                          description="x", owner_user_id="rev-user", is_enabled=True))
        db.commit()

    def enabled():
        with factory() as db:
            return "rev-toggle" in resolver.resolve_all_runtime_enabled(db, "rev-user")[0]

    resolver.invalidate_capability_cache()
    try:
        assert enabled()
        # Writing straight to the database leaves this process's cache in place, as another worker would.
        for value in (False, True, False):
            with factory() as db:
                CatalogService(db).update_override("rev-user", "skill", "rev-toggle", value)
            assert enabled() is value
    finally:
        resolver.invalidate_capability_cache()


def test_only_a_desktop_asks_its_cloud_bridge_for_connectors(factory, monkeypatch):
    """On a server the answer is the list itself, at the price of five queries a turn."""
    from core.capabilities.catalog import resolver

    asked = []
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT", raising=False)
    monkeypatch.setattr(resolver, "apply_to_enabled_mcp_ids", lambda ids: asked.append(1) or ids)
    monkeypatch.setattr(resolver, "bridge_context", lambda: None)
    with factory() as db:
        on_server = resolver.resolve_all_runtime_enabled(db, "rev-bridge")
        assert on_server[2] and asked == []
        monkeypatch.setattr(resolver, "bridge_context", lambda: {"servers": []})
        assert resolver.resolve_all_runtime_enabled(db, "rev-bridge") == on_server
    assert asked == [1]
