"""Progressive plugin loading（渐进式插件加载）单元测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import core.agent.mcp.lifetime as mcp_pool
import core.capabilities.catalog.resolver as catalog_resolver
import pytest
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools import plugin_activation
from core.capabilities.mcp.configured_servers import McpServerConfigService
from core.capabilities.plugins import progressive_loading as plugin_loader
from core.capabilities.skills.loading import loader_factory as loader_factory_module
from core.foundation.db.models import ChatSession, InstalledPlugin, UserShadow
from tests.db_support import file_engine, session_factory, share_factory

USER = "ppl_user"
CHAT = "ppl_chat_1"


@pytest.fixture()
def ppl_env(tmp_path, monkeypatch):
    """Isolated sqlite DB bound to SessionLocal + stubbed MCP/skill services."""
    engine = file_engine(tmp_path / "ppl.db")
    TestSession = session_factory(engine)
    share_factory(monkeypatch, TestSession)

    with TestSession() as db:
        db.add_all([
            UserShadow(user_id=USER, username=USER),
            ChatSession(chat_id=CHAT, user_id=USER, title="t"),
            InstalledPlugin(
                install_id="crawler@global", slug="crawler", name="爬虫插件",
                description="抓取网页并结构化。",
                component_ids={"skills": ["crawler-scrape-a1"], "mcp": ["crawler_mcp"]},
            ),
            InstalledPlugin(
                install_id="localtool@global", slug="localtool", name="本地工具",
                description="stdio 形态的本地插件。",
                component_ids={"skills": [], "mcp": ["local_stdio_mcp"]},
            ),
            InstalledPlugin(
                install_id="secret@other", slug="secret", name="别人的私有插件",
                description="不可见。", owner_user_id="someone_else",
                component_ids={"skills": [], "mcp": ["crawler_mcp"]},
            ),
        ])
        db.commit()

    server_cfgs = {
        "crawler_mcp": {"transport": "streamable_http", "url": "http://mcp:9999/mcp"},
        "local_stdio_mcp": {"transport": "stdio", "command": "python"},
    }
    svc = SimpleNamespace(
        get_all_servers=lambda enabled_only=True: dict(server_cfgs),
        get_owned_servers=lambda uid, enabled_only=False: {},
    )
    monkeypatch.setattr(McpServerConfigService, "get_instance", classmethod(lambda cls: svc))

    meta = {"crawler-scrape-a1": SimpleNamespace(description="抓取单页", tags=[], mcp_server_ids=[])}
    loader_stub = SimpleNamespace(load_all_metadata=lambda: dict(meta), get_skill_dir=lambda sid: None)
    monkeypatch.setattr(loader_factory_module, "get_skill_loader", lambda: loader_stub)
    try:
        yield SimpleNamespace(Session=TestSession, loader=loader_stub, server_cfgs=server_cfgs)
    finally:
        engine.dispose()


def _resolve(env, **overrides):
    kwargs = dict(
        user_id=USER,
        chat_id=CHAT,
        enabled_skill_ids=["crawler-scrape-a1", "plain-skill"],
        enabled_mcp_ids=["crawler_mcp", "local_stdio_mcp", "internet_search"],
        invoked_skill_ids=None,
        invoked_mcp_ids=None,
    )
    kwargs.update(overrides)
    return plugin_loader.resolve_progressive_plugins(**kwargs)


def _set_activated(env, plugins: list[str], *, extra_plugin: InstalledPlugin | None = None):
    with env.Session() as db:
        if extra_plugin is not None:
            db.add(extra_plugin)
        row = db.query(ChatSession).filter(ChatSession.chat_id == CHAT).first()
        row.extra_data = {"activated_plugins": plugins}
        db.commit()


def _make_runtime(env, toolkit, **overrides):
    return plugin_activation.PluginRuntime(**{
        "request": SimpleNamespace(current_user_id=USER, chat_id=CHAT, capability_scope="", isolated=False),
        "agent": SimpleNamespace(),
        "toolkit": toolkit,
        "permission_context": SimpleNamespace(allow_rules={}),
        "close_list": [],
        "loader": env.loader,
        "chat_id": CHAT,
        "user_id": USER,
        "enabled_kb_ids": [],
        "ontology_runtime": {},
        **overrides,
    })


def _resp_text(resp) -> str:
    return "".join(getattr(b, "text", "") for b in resp.content)


async def _discover(key, cfg, *, interactions, scope):
    from agentscope.tool import FunctionTool
    from core.agent.mcp.lifetime import MCPResource

    assert interactions.agent is not None and interactions.request.chat_id == CHAT and scope == (USER, CHAT, "")

    async def crawl():
        return "ok"

    return MCPResource(key, tools=[FunctionTool(crawl, name=name) for name in ("crawl_url", "crawl_site")])


def test_defers_visible_http_plugin_and_keeps_stdio_eager(ppl_env):
    res = _resolve(ppl_env)
    assert [p.slug for p in res.deferred] == ["crawler"] and [p.slug for p in res.directory] == ["crawler"]
    assert res.deferred_skill_ids == {"crawler-scrape-a1"} and res.deferred_mcp_ids == {"crawler_mcp"}
    assert "plain-skill" not in res.deferred_skill_ids and "internet_search" not in res.deferred_mcp_ids


def test_activated_plugin_stays_eager_but_remains_in_directory(ppl_env):
    _set_activated(ppl_env, ["crawler"])
    res = _resolve(ppl_env)
    assert res.deferred == [] and [p.slug for p in res.directory] == ["crawler"] and res.activated_slugs == ["crawler"]


def test_explicit_invocation_pins_activation(ppl_env):
    res = _resolve(ppl_env, invoked_skill_ids=["crawler-scrape-a1"])
    assert res.deferred == [] and "crawler" in res.activated_slugs
    assert plugin_loader.load_activated_plugin_slugs(CHAT) == ["crawler@global"]


@pytest.mark.parametrize("stored", ["crawler@global", "crawler"], ids=["exact_install_id", "legacy_slug"])
def test_sticky_activation_restores_capabilities(ppl_env, monkeypatch, stored):
    _set_activated(ppl_env, [stored])
    monkeypatch.setattr(
        catalog_resolver,
        "resolve_explicit_runtime_capabilities",
        lambda db, user_id, *, skill_ids=None, mcp_ids=None: (list(skill_ids or []), list(mcp_ids or []), [], []),
    )
    sticky = plugin_loader.resolve_sticky_plugin_capabilities(user_id=USER, chat_id=CHAT)
    assert sticky.install_ids == ["crawler@global"]
    if "@" in stored:
        assert sticky.slugs == ["crawler"]
    assert sticky.skill_ids == ["crawler-scrape-a1"] and sticky.mcp_ids == ["crawler_mcp"]


def test_directory_section_stable_and_empty_safe(ppl_env):
    section = plugin_loader.build_plugin_directory_section(_resolve(ppl_env).directory)
    assert "`crawler`" in section and "爬虫插件" in section and "load_plugin" in section
    assert plugin_loader.build_plugin_directory_section([]) == ""
    _set_activated(ppl_env, ["crawler"])
    assert plugin_loader.build_plugin_directory_section(_resolve(ppl_env).directory) == section


@pytest.mark.asyncio
async def test_load_plugin_tool_activates_in_place(ppl_env, tmp_path, monkeypatch):
    from core.agent.loop.compacting_agent import bind_prompt_surface
    from core.agent.loop.toolkit import OntologyFilteredToolkit
    from core.agent.turn.preparation.budget import compaction_budget_inputs
    from core.chat.compaction import service as compaction
    from core.chat.service import ChatService

    monkeypatch.setattr(mcp_pool, "discover", _discover)
    skill_dir = tmp_path / "crawler-scrape-a1"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: crawler-scrape-a1\ndescription: 抓取单页\n---\nbody", encoding="utf-8")
    ppl_env.loader.get_skill_dir = lambda sid: str(skill_dir)

    res = _resolve(ppl_env)
    collector = ToolAssembly()
    tk = OntologyFilteredToolkit(tools=[], mcps=[])
    budget_agent = SimpleNamespace()
    tk.set_execution_surface_listener(lambda surface: bind_prompt_surface(budget_agent, "base system prompt", surface))
    initial_surface = await tk.freeze_execution_surface()
    runtime = _make_runtime(ppl_env, tk, connected_keys={"internet_search"}, allowed_skill_dirs=[])

    plugin_activation.register_load_plugin(collector, res.deferred_by_slug(), runtime)
    tool = next(t for t in collector if t.name == "load_plugin")

    text = _resp_text(await tool._func(plugin="crawler"))
    assert "已加载" in text and "crawl_url" in text and "crawler-scrape-a1" in text

    basic = tk.tool_groups[0]
    assert len(basic.tools) == 2 and len(runtime.close_list) == 1
    assert set(runtime.permission_context.allow_rules) == {"crawl_url", "crawl_site"}
    assert len(basic.skills_or_loaders) == 1
    assert runtime.allowed_skill_dirs == [str(skill_dir)] and "crawler" in runtime.activated_slugs
    assert plugin_loader.load_activated_plugin_slugs(CHAT) == ["crawler@global"]

    # Callable in this turn, before the next model request re-freezes.
    assert (await tk.check_tool_available("crawl_url", [])).name == "crawl_url"

    final_surface = await tk.freeze_execution_surface()
    assert final_surface.generation > initial_surface.generation
    assert budget_agent._jx_compaction_tool_schemas is final_surface.model_tool_schemas
    assert any(s.get("function", {}).get("name") == "crawl_url" for s in budget_agent._jx_compaction_tool_schemas)
    assert "crawler-scrape-a1" in budget_agent._jx_compaction_system_prompt

    async def fake_summary(history, *, timeout):
        return "plugin-aware summary"

    monkeypatch.setattr("core.chat.compaction.summary.summarize", fake_summary)
    with ppl_env.Session() as db:
        ChatService(db).add_message(CHAT, "user", "earlier context " * 20000)
        ChatService(db).add_message(CHAT, "assistant", "Earlier response.")
        ChatService(db).add_message(CHAT, "user", "compact after plugin load")
    assert await compaction.run_post_turn_compaction(CHAT, budget_inputs=compaction_budget_inputs(budget_agent, 4096))
    with ppl_env.Session() as db:
        estimate = ChatService(db).get_latest_compaction_checkpoint(CHAT).extra_data["replacement_manifest"]["budget_estimate"]
    assert estimate["tool_schema_tokens"] > 0
    assert estimate["system_prompt_tokens"] > compaction.rules.approx_token_count("base system prompt")

    assert "无需重复调用" in _resp_text(await tool._func(plugin="crawler")) and len(basic.tools) == 2
    text3 = _resp_text(await tool._func(plugin="nope"))
    assert "未找到插件" in text3 and "`crawler`" in text3


def test_resolve_bound_defers_http_plugins_and_applies_skill_filter(ppl_env):
    res = plugin_loader.resolve_bound_progressive_plugins(
        ["crawler@global", "localtool@global", "missing@global"],
        skill_filter=lambda sids: [s for s in sids if s != "crawler-scrape-a1"],
    )
    assert [p.slug for p in res.deferred] == ["crawler"]
    assert res.deferred_skill_ids == set() and res.deferred_mcp_ids == {"crawler_mcp"}
    assert all(p.slug != "localtool" for p in res.directory)


def test_load_plugin_no_persist_for_subagent_runtime(ppl_env, tmp_path, monkeypatch):
    from agentscope.tool import Toolkit

    monkeypatch.setattr(mcp_pool, "discover", _discover)
    res = plugin_loader.resolve_bound_progressive_plugins(["crawler@global"])
    collector = ToolAssembly()
    runtime = _make_runtime(ppl_env, Toolkit(tools=[], mcps=[]), persist=False)
    plugin_activation.register_load_plugin(collector, res.deferred_by_slug(), runtime)
    tool = next(t for t in collector if t.name == "load_plugin")
    assert "已加载" in _resp_text(asyncio.run(tool._func(plugin="crawler")))
    assert "crawler" in runtime.activated_slugs and plugin_loader.load_activated_plugin_slugs(CHAT) == []


def test_components_shared_with_an_eager_plugin_are_not_withheld(ppl_env):
    _set_activated(
        ppl_env,
        ["crawler"],
        extra_plugin=InstalledPlugin(
            install_id="reporter@global", slug="reporter", name="报告插件",
            description="与爬虫插件共用同一技能与 MCP。",
            component_ids={"skills": ["crawler-scrape-a1"], "mcp": ["crawler_mcp"]},
        ),
    )
    res = _resolve(ppl_env)
    assert [p.slug for p in res.deferred] == ["reporter"] and res.activated_slugs == ["crawler"]
    assert res.deferred_skill_ids == set() and res.deferred_mcp_ids == set()


@pytest.mark.parametrize("broken", [None, "b"])
async def test_a_plugins_servers_connect_together_and_all_or_nothing(monkeypatch, broken):
    """All connects are under way at once; tools keep the plugin's order whoever answers first."""
    from core.capabilities.plugins.progressive_loading.models import DeferredPlugin

    started, closed = [], []
    everyone = asyncio.Event()

    async def discover(key, cfg, **_kwargs):
        started.append(key)
        if len(started) == 3:
            everyone.set()
        await everyone.wait()
        await asyncio.sleep({"a": 0.03, "b": 0.01, "c": 0}[key])
        if key == broken:
            raise ConnectionError(key)

        async def close():
            closed.append(key)

        return SimpleNamespace(tools=[SimpleNamespace(name=f"{key}_tool")], close=close)

    monkeypatch.setattr(mcp_pool, "discover", discover)
    monkeypatch.setattr(plugin_activation, "_configured_servers", lambda user_id: dict.fromkeys("abc", {}))
    monkeypatch.setattr(plugin_activation, "inject_runtime_headers", lambda servers, **_kwargs: servers)
    live = SimpleNamespace(tools=[], skills_or_loaders=[])
    runtime = plugin_activation.PluginRuntime(
        "u", "c", None, toolkit=SimpleNamespace(tool_groups=[live]), close_list=[], persist=False
    )
    plugins = {"p": DeferredPlugin("p@global", "p", "P", "", mcp_ids=["a", "b", "c"])}
    work = asyncio.wait_for(plugin_activation.activate_plugin(plugins, runtime, "p"), 5)
    if broken:
        with pytest.raises(RuntimeError, match="插件 MCP 服务不可用：b"):
            await work
        assert live.tools == [] and sorted(closed) == ["a", "c"]
        assert not runtime.close_list and not runtime.activated_slugs
    else:
        await work
        assert [tool.name for tool in live.tools] == ["a_tool", "b_tool", "c_tool"]
        assert closed == [] and len(runtime.close_list) == 3
