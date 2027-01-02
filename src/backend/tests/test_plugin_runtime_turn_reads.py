"""The plugin resolvers of one turn share its reads; transport lookup decrypts nothing."""

from __future__ import annotations

import pytest
from sqlalchemy import event

from core.capabilities.plugins import progressive_loading as plugin_loader
from core.foundation.db.models import AdminMcpServer, ChatSession, InstalledPlugin
from core.agent.assembly.turn_inputs import TurnInputs
from tests.test_plugin_progressive_loading import CHAT, USER, ppl_env  # noqa: F401 - fixture


@pytest.fixture
def statements(ppl_env):  # noqa: F811
    seen = []
    engine = ppl_env.Session.kw["bind"]

    def record(conn, cursor, statement, *args):
        seen.append(statement.lower())

    event.listen(engine, "before_cursor_execute", record)
    yield seen
    event.remove(engine, "before_cursor_execute", record)


def _allow_explicit(monkeypatch):
    import core.capabilities.catalog.resolver as resolver

    monkeypatch.setattr(
        resolver,
        "resolve_explicit_runtime_capabilities",
        lambda db, user_id, *, skill_ids=None, mcp_ids=None: (
            list(skill_ids or []), list(mcp_ids or []), [], []
        ),
    )


def test_sticky_and_progressive_resolution_read_the_chat_and_plugins_once(
    ppl_env, statements, monkeypatch  # noqa: F811
):
    with ppl_env.Session() as db:
        db.get(ChatSession, CHAT).extra_data = {"activated_plugins": ["crawler@global"]}
        db.commit()
    _allow_explicit(monkeypatch)
    inputs = TurnInputs()

    def chat_extra_data():
        return inputs.chat_extra_data(CHAT)

    def installations():
        return inputs.visible_plugins(USER)

    statements.clear()
    sticky = plugin_loader.resolve_sticky_plugin_capabilities(
        user_id=USER,
        chat_id=CHAT,
        load_extra_data=chat_extra_data,
        load_installations=installations,
    )
    progressive = plugin_loader.resolve_progressive_plugins(
        user_id=USER,
        chat_id=CHAT,
        enabled_skill_ids=["crawler-scrape-a1"],
        enabled_mcp_ids=["crawler_mcp"],
        load_extra_data=chat_extra_data,
        load_installations=installations,
    )

    assert sticky.install_ids == ["crawler@global"]
    assert progressive.activated_slugs == ["crawler"] and progressive.deferred == []
    assert sum("from chat_sessions" in s for s in statements) == 1
    assert sum("from installed_plugins" in s for s in statements) == 1


def test_without_turn_reads_each_resolver_reads_for_itself(ppl_env, monkeypatch):  # noqa: F811
    with ppl_env.Session() as db:
        db.get(ChatSession, CHAT).extra_data = {"activated_plugins": ["crawler"]}
        db.commit()
    _allow_explicit(monkeypatch)
    sticky = plugin_loader.resolve_sticky_plugin_capabilities(user_id=USER, chat_id=CHAT)
    assert sticky.install_ids == ["crawler@global"]
    assert plugin_loader.load_activated_plugin_slugs(CHAT) == ["crawler"]


def test_a_failed_turn_read_restores_nothing(ppl_env):  # noqa: F811
    def broken():
        raise RuntimeError("db down")

    assert plugin_loader.load_activated_plugin_slugs(CHAT, broken) == []


def test_users_own_servers_are_classified_from_their_transport_columns(ppl_env, monkeypatch):  # noqa: F811
    """The user's MCPs decide deferral by transport; credentials are never materialized."""
    from core.capabilities.mcp.configured_servers import McpServerConfigService

    svc = McpServerConfigService.get_instance()

    def forbidden(*args, **kwargs):
        raise AssertionError("owned server configs (decryption, OAuth) must not be built")

    monkeypatch.setattr(svc, "get_owned_servers", forbidden, raising=False)
    with ppl_env.Session() as db:
        db.add_all([
            AdminMcpServer(
                server_id="mine_http", display_name="mine", transport="streamable_http", url="http://mine:1/mcp",
                headers={"Authorization": "ciphertext"}, owner_user_id=USER, is_enabled=False,
            ),
            AdminMcpServer(
                server_id="mine_stdio", display_name="mine stdio", transport="stdio", command="python",
                url="http://left-over:1/mcp",  # a stale column must not make it remote
                owner_user_id=USER,
            ),
            AdminMcpServer(
                server_id="theirs_http", display_name="theirs", transport="streamable_http",
                url="http://theirs:1/mcp", owner_user_id="someone_else",
            ),
        ])
        for slug, mcp in (("mine", "mine_http"), ("minestdio", "mine_stdio"), ("theirs", "theirs_http")):
            db.add(InstalledPlugin(
                install_id=f"{slug}@global", slug=slug, name=slug, description=slug,
                component_ids={"skills": [], "mcp": [mcp]},
            ))
        db.commit()

    res = plugin_loader.resolve_progressive_plugins(
        user_id=USER,
        chat_id=CHAT,
        enabled_skill_ids=[],
        enabled_mcp_ids=["mine_http", "mine_stdio", "theirs_http"],
    )
    # Remote: deferred. stdio, or another user's server (no transport known): eager.
    assert [p.slug for p in res.deferred] == ["mine"]


def test_unreadable_user_servers_still_classify_local_plugin_servers(ppl_env, monkeypatch):  # noqa: F811
    """A failed database overlay leaves the local plugin overlay in place, as before."""
    from core.capabilities.plugins.progressive_loading import resolution

    def broken(user_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(resolution, "_user_server_transports", broken)
    monkeypatch.setattr(
        resolution,
        "local_plugin_configs",
        lambda user_id, enabled_only=True: {"local_http": {"transport": "streamable_http"}},
    )
    assert resolution._server_configs(USER)["local_http"] == {"transport": "streamable_http"}


@pytest.mark.asyncio
async def test_assembly_phases_hand_the_turns_reads_to_both_plugin_resolvers(monkeypatch):
    """Sticky restore and progressive deferral read ChatSession and InstalledPlugin once per turn."""
    from types import SimpleNamespace

    from core.capabilities.plugins.progressive_loading import models as runtime_models
    from core.agent.assembly.capability_selection import CapabilitySelection, ModeBindings
    from core.agent.assembly.scope import AssemblyScope
    from core.agent.assembly.selection.progressive_bindings import progressive_bindings
    from core.agent.assembly.selection.sticky_capabilities import sticky_capabilities

    reads = {"chat": 0, "plugins": 0}
    rows = [object()]

    def read_chat(chat_id):
        reads["chat"] += 1
        return {"activated_plugins": ["p@global"]}

    def read_plugins(user_id):
        reads["plugins"] += 1
        return rows

    seen = []

    def resolver(result):
        def resolve(*, user_id, chat_id, load_extra_data=None, load_installations=None, **_):
            seen.append((chat_id, load_extra_data(), load_installations()))
            return result
        return resolve

    monkeypatch.setattr("core.foundation.db.repository.chat.read_chat_extra_data", read_chat)
    monkeypatch.setattr(runtime_models, "load_visible_installations", read_plugins)
    monkeypatch.setattr(plugin_loader, "resolve_sticky_plugin_capabilities",
                        resolver(plugin_models_sticky()))
    monkeypatch.setattr(plugin_loader, "resolve_progressive_plugins",
                        resolver(SimpleNamespace(deferred_skill_ids=[], deferred_mcp_ids=[], directory="")))
    monkeypatch.setattr(plugin_loader, "progressive_plugin_loading_enabled", lambda: True)
    # Both resolvers run only outside a run-scoped capability set; pin that so state
    # another test leaves behind cannot skip one of them.
    monkeypatch.setattr("core.agent.assembly.selection.sticky_capabilities.has_run_capabilities", lambda: False)
    monkeypatch.setattr("core.agent.assembly.selection.progressive_bindings.has_run_capabilities", lambda: False)
    monkeypatch.setattr(
        "core.agent.assembly.selection.session_capabilities.resolve_session_activated_capabilities",
        lambda *, user_id, chat_id, load_extra_data: (load_extra_data(), SimpleNamespace(skill_ids=[], mcp_ids=[]))[1],
    )
    monkeypatch.setattr("core.agent.assembly.selection.capabilities.filter_skill_ids_for_user", lambda ids, uid: ids)
    monkeypatch.setattr("core.agent.assembly.selection.capabilities.mcp_ids_bound_to_skills", lambda ids: [])
    request = SimpleNamespace(
        enabled_skill_ids=["s"], enabled_mcp_ids=["m"], enabled_kb_ids=[], derived_main=False,
        capability_source_chat_id=None, chat_id=CHAT, current_user_id=USER, disable_tools=False,
        turbo_mode=False, user_agent=None, profile=None, invoked_skill_ids=None, invoked_mcp_ids=None,
    )
    inputs = TurnInputs()

    scope = AssemblyScope()
    selection = CapabilitySelection(mode=ModeBindings(manual_invoke=False))
    await sticky_capabilities(request, inputs, scope, selection)
    await progressive_bindings(request, inputs, scope, selection)

    assert [(chat, data, found) for chat, data, found in seen] == [
        (CHAT, {"activated_plugins": ["p@global"]}, rows),
        (CHAT, {"activated_plugins": ["p@global"]}, rows),
    ]
    assert reads == {"chat": 1, "plugins": 1}


def plugin_models_sticky():
    from core.capabilities.plugins.progressive_loading.models import StickyPluginCapabilities

    return StickyPluginCapabilities()


def test_shared_servers_need_no_read_of_the_users_own(ppl_env, statements):  # noqa: F811
    """A turn whose plugins use only shared servers does not query the user's; none, no lookup."""
    kwargs = dict(user_id=USER, chat_id=CHAT, enabled_mcp_ids=["crawler_mcp"])
    res = plugin_loader.resolve_progressive_plugins(enabled_skill_ids=[], **kwargs)
    assert [p.slug for p in res.deferred] == ["crawler"]
    assert not any("mcp_user_grants" in s for s in statements)

    statements.clear()
    kwargs["enabled_mcp_ids"] = []
    assert not plugin_loader.resolve_progressive_plugins(enabled_skill_ids=[], **kwargs).directory
    assert len(statements) == 1 and "ui_contributions" not in statements[0]
