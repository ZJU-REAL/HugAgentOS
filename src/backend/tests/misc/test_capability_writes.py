"""Capability settings: writers that share a row keep each other's changes, and changes are whole."""
import asyncio
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from core.capabilities.catalog import persistence, public_catalog
from core.capabilities.catalog.overrides import CatalogService
from core.capabilities.mcp.oauth.token_storage import OAuthBundleStorage
from core.capabilities.plugins.management import bundle_upgrade, cloud
from core.capabilities.plugins.packaging import runtime_assets
from core.capabilities.plugins.progressive_loading.activation_history import record_plugin_activation
from core.capabilities.skills import icons
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import AdminMcpServer, CatalogOverride, ChatSession, ContentBlock, InstalledPlugin, UserShadow
from core.foundation.db.models.plugin_resource import PluginResourcePackage
from sqlalchemy import event
from tests.db_support import file_engine, session_factory, share_factory


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "capabilities.db", timeout=10)
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)
    with factory() as db:
        db.add(UserShadow(user_id="u1", username="u1"))
        db.flush()
        db.add(ChatSession(chat_id="c1", user_id="u1", title="t", extra_data={}))
        db.commit()
    yield factory
    engine.dispose()


@contextmanager
def _meanwhile(factory, table, write):
    """Another request runs ``write(db)`` between this one's read and its UPDATE of ``table``;
    it is given time to finish there, and waits when the row is locked."""
    def other():
        with factory() as db:
            write(db)
            db.commit()

    thread = threading.Thread(target=other)
    engine = factory.kw["bind"]

    def before(conn, cursor, statement, *_):
        if statement.startswith(f"UPDATE {table}") and thread.ident is None:
            thread.start()
            thread.join(0.4)

    event.listen(engine, "before_cursor_execute", before)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", before)
        thread.join()


def test_loading_a_plugin_keeps_the_plan_another_tool_saved(sessions):
    def save_plan(db):
        merge_json(db, ChatSession.extra_data, ChatSession.chat_id == "c1", {"plan_progress": {"step": 1}})

    with _meanwhile(sessions, "chat_sessions", save_plan):
        record_plugin_activation("c1", ["install-1"])
    record_plugin_activation("c1", ["install-1", "install-2"])
    with sessions() as db:
        assert db.get(ChatSession, "c1").extra_data == {
            "plan_progress": {"step": 1}, "activated_plugins": ["install-1", "install-2"]}


def test_two_administrators_set_different_icons(sessions):
    with sessions() as db:
        icons.set_skill_icon(db, "first", "preset:doc")
        with _meanwhile(sessions, "content_blocks", lambda other: icons.set_skill_icon(other, "theirs", "preset:pen")):
            icons.set_skill_icon(db, "mine", "preset:book")
        icons.delete_skill_icon(db, "first")
    with sessions() as db:
        assert icons.get_skill_icons(db) == {"mine": "preset:book", "theirs": "preset:pen"}


def test_two_administrators_switch_different_items(sessions):
    def catalog(**switched):
        return {"skills": [{"id": i, "enabled": switched.get(i, True)} for i in ("a", "b", "c")]}

    def stored():
        with sessions() as db:
            return [(c["id"], c["enabled"]) for c in db.get(ContentBlock, persistence.BLOCK_ID).payload["skills"]]

    persistence.save(catalog(a=False), kind="skills", item_id="a")
    # Read before the first switch was saved.
    persistence.save(catalog(b=False), kind="skills", item_id="b")
    assert stored() == [("a", False), ("b", False), ("c", True)]
    persistence.save({"skills": catalog()["skills"][::-1]}, kind="skills")
    assert stored() == [("c", True), ("b", False), ("a", False)]
    persistence.save({"skills": [*catalog()["skills"], {"id": "new", "enabled": False}]}, kind="skills", item_id="new")
    assert stored()[-1] == ("new", False)


def test_a_failed_read_is_not_shown_to_everybody_else(sessions, monkeypatch):
    public_catalog.invalidate_runtime_catalog_cache()
    calls = []

    def skills(db, **_):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database unavailable")
        return [{"id": "s1"}]

    monkeypatch.setattr(public_catalog, "_public_db_skill_items", skills)
    with sessions() as db:
        read = [public_catalog._public_db_overlay(db, include_runtime_details=False)[0] for _ in range(3)]
    public_catalog.invalidate_runtime_catalog_cache()
    assert read == [[], [{"id": "s1"}], [{"id": "s1"}]]
    assert len(calls) == 2


def test_a_plugins_parts_are_switched_together(sessions, monkeypatch):
    items = [("skill", "s1"), ("mcp", "m1"), ("mcp", "m2")]

    def overrides():
        with sessions() as db:
            return {(o.kind, o.item_id): o.enabled for o in db.query(CatalogOverride)}

    with sessions() as db:
        CatalogService(db).update_overrides("u1", items, True)
    assert overrides() == dict.fromkeys(items, True)

    def fail(session, *_):
        if any(isinstance(row, CatalogOverride) and row.item_id == "m2" for row in session.dirty):
            raise RuntimeError("connection lost")

    with sessions() as db:
        event.listen(db, "before_flush", fail)
        with pytest.raises(RuntimeError):
            CatalogService(db).update_overrides("u1", items, False)
    assert overrides() == dict.fromkeys(items, True)


def test_tokens_are_saved_off_the_event_loop(sessions, monkeypatch):
    from mcp.shared.auth import OAuthToken

    storage, threads = OAuthBundleStorage({}, server_id="m1"), []
    monkeypatch.setattr(storage, "_persist", lambda: threads.append(threading.get_ident()))
    asyncio.run(storage.set_tokens(OAuthToken(access_token="t", token_type="Bearer")))
    assert threads and threads[0] != threading.get_ident()


def test_known_package_assets_are_not_read_again(sessions):
    with sessions() as db:
        revision = runtime_assets.retain(db, None, prepared=("a" * 64, b"zip"))
        db.commit()
        db.expire_all()
        statements = []
        event.listen(db.get_bind(), "before_cursor_execute", lambda *a: statements.append(a[2]))
        assert runtime_assets.retain(db, None, prepared=(revision, b"zip")) == revision
        assert statements and not any("archive" in s for s in statements)
        assert db.query(PluginResourcePackage).count() == 1


@pytest.mark.parametrize("lock", [False, True])
def test_only_a_change_locks_a_plugins_components(sessions, lock):
    from sqlalchemy.dialects import postgresql

    with sessions() as db:
        seen = []
        event.listen(db, "do_orm_execute", lambda state: seen.append(
            str(state.statement.compile(dialect=postgresql.dialect()))))
        cloud._revision(db, "plugin", SimpleNamespace(slug="p", owner_user_id="u1"), {"revision": "r"}, lock=lock)
    assert len(seen) == 2 and all(("FOR UPDATE" in s) is lock for s in seen)


def test_an_interrupted_upgrade_does_not_forget_what_was_switched_off(db_session, monkeypatch):
    """The new version number and the switches are one commit: a later start skips the number."""
    from core.capabilities.plugins import management
    from core.foundation.config.settings import settings
    from extensions.mcp_servers._ports import PORTS
    from extensions.paths import PLUGINS_DIR

    db, slug = db_session, "skill-manager"
    monkeypatch.setattr("core.foundation.harness.registry.run_capabilities.has_run_capabilities", lambda: False)
    management.import_plugin(db, PLUGINS_DIR / "marketplace" / slug, owner_user_id=None)
    row = db.query(InstalledPlugin).filter_by(slug=slug).one()
    server = db.query(AdminMcpServer).filter_by(source_plugin=slug).one()
    server.url = f"http://{settings.server.mcp_host}:{PORTS[slug.replace('-', '_')]}/mcp/"
    server.is_enabled, row.version, row.source = False, "1.0.0", "builtin"
    db.commit()
    install_id, server_id = row.install_id, server.server_id

    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("core.capabilities.plugins.management.change_effects.refresh_after_change", interrupted)
        with pytest.raises(KeyboardInterrupt):
            bundle_upgrade.refresh(db)
    db.rollback()
    db.expire_all()
    assert db.get(InstalledPlugin, install_id).version == "2.0.0"
    assert db.get(AdminMcpServer, server_id).is_enabled is False


def test_two_requests_cannot_both_take_the_last_agent_place(db_session, monkeypatch):
    if db_session.get_bind().dialect.name != "postgresql":
        pytest.skip("needs row locks (TEST_DATABASE_URL on PostgreSQL)")
    from core.capabilities.agents import service
    from core.capabilities.agents.edition import UserAgentService
    from core.foundation.db.models import UserAgent

    monkeypatch.setattr(service, "MAX_USER_AGENTS", 1)
    db_session.add(UserShadow(user_id="u1", username="u1"))
    db_session.commit()
    factory, barrier, outcomes = session_factory(db_session.get_bind()), threading.Barrier(2), []

    def create(name):
        with factory() as db:
            service = UserAgentService(db)
            real = service._validate_build
            service._validate_build = lambda *a, **k: (time.sleep(0.5), real(*a, **k))[1]  # between check and insert
            barrier.wait()
            try:
                service.create("u1", None, "user", {"name": name})
                outcomes.append("created")
            except ValueError:
                outcomes.append("refused")

    threads = [threading.Thread(target=create, args=(name,)) for name in ("one", "two")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == ["created", "refused"]
    assert db_session.query(UserAgent).count() == 1
