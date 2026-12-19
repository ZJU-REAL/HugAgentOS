"""Progressive plugin loading（渐进式插件加载）单元测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import core.capabilities.catalog.resolver as catalog_resolver
import core.llm.mcp.lifetime as mcp_pool
import pytest
from core.capabilities.mcp.service import McpServerConfigService
from core.capabilities.plugins import runtime as plugin_loader
from core.capabilities.skills import loader_factory as loader_factory_module
from core.db.models import ChatSession, InstalledPlugin, UserShadow
from core.llm.factory.tools.definitions import ToolAssembly
from core.llm.tools import plugin_activation
from core.sandbox.permissions.tool_specs import ToolPermissionRegistry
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
    rt = {
        "request": SimpleNamespace(current_user_id=USER, chat_id=CHAT, capability_scope="", isolated=False),
        "agent": SimpleNamespace(),
        "activated_slugs": set(),
        "connected_keys": set(),
        "toolkit": toolkit,
        "permission_context": SimpleNamespace(allow_rules={}),
        "permission_registry": ToolPermissionRegistry(),
        "close_list": [],
        "loader": env.loader,
        "chat_id": CHAT,
        "user_id": USER,
        "enabled_kb_ids": [],
        "channel_origin": None,
        "reranker_enabled": False,
        "approval_available": False,
        "ontology_runtime": {},
    }
    rt.update(overrides)
    return rt


def _resp_text(resp) -> str:
    return "".join(getattr(b, "text", "") for b in resp.content)


async def _discover(key, cfg, *, interactions, scope):
    from agentscope.tool import FunctionTool
    from core.llm.mcp.lifetime import MCPResource

    assert interactions.agent is not None and interactions.request.chat_id == CHAT and scope == (USER, CHAT, "")

    async def crawl():
        return "ok"

    return MCPResource(key, tools=[FunctionTool(crawl, name=name) for name in ("crawl_url", "crawl_site")])


def test_defers_visible_http_plugin_and_keeps_stdio_eager(ppl_env):
    res = _resolve(ppl_env)
    assert [p.slug for p in res.deferred] == ["crawler"] and [p.slug for p in res.directory] == ["crawler"]
    assert res.deferred_skill_ids == {"crawler-scrape-a1"} and res.deferred_mcp_ids == {"crawler_mcp"}
    assert "plain-skill" not in res.deferred_skill_ids and "internet_search" not in res.deferred_mcp_ids


def test_disabled_components_make_plugin_ineligible(ppl_env):
    res = _resolve(ppl_env, enabled_skill_ids=[], enabled_mcp_ids=["internet_search"])
    assert res.deferred == [] and res.directory == []


def test_activated_plugin_stays_eager_but_remains_in_directory(ppl_env):
    _set_activated(ppl_env, ["crawler"])
    res = _resolve(ppl_env)
    assert res.deferred == [] and [p.slug for p in res.directory] == ["crawler"] and res.activated_slugs == ["crawler"]


def test_explicit_invocation_pins_activation(ppl_env):
    res = _resolve(ppl_env, invoked_skill_ids=["crawler-scrape-a1"])
    assert res.deferred == [] and "crawler" in res.activated_slugs
    assert plugin_loader.load_activated_plugin_slugs(CHAT) == ["crawler@global"]


@pytest.mark.parametrize(
    "stored,check_slugs",
    [(["crawler@global"], True), (["crawler"], False)],
    ids=["exact_install_id", "legacy_slug"],
)
def test_sticky_activation_restores_capabilities(ppl_env, monkeypatch, stored, check_slugs):
    _set_activated(ppl_env, stored)
    monkeypatch.setattr(
        catalog_resolver,
        "resolve_explicit_runtime_capabilities",
        lambda db, user_id, *, skill_ids=None, mcp_ids=None: (list(skill_ids or []), list(mcp_ids or []), [], []),
    )
    sticky = plugin_loader.resolve_sticky_plugin_capabilities(user_id=USER, chat_id=CHAT)
    assert sticky.install_ids == ["crawler@global"]
    if check_slugs:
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
    from core.agent_runtime.budget import _compaction_budget_inputs
    from core.chat.compaction import service as compaction
    from core.chat.service import ChatService
    from core.llm.factory.runtime.evidence import cache_compaction_execution_surface
    from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit

    monkeypatch.setattr(mcp_pool, "discover", _discover)
    skill_dir = tmp_path / "crawler-scrape-a1"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: crawler-scrape-a1\ndescription: 抓取单页\n---\nbody", encoding="utf-8")
    ppl_env.loader.get_skill_dir = lambda sid: str(skill_dir)

    res = _resolve(ppl_env)
    collector = ToolAssembly()
    tk = OntologyFilteredToolkit(tools=[], mcps=[])
    budget_agent = SimpleNamespace()
    tk.set_execution_surface_listener(lambda surface: cache_compaction_execution_surface(budget_agent, "base system prompt", surface))
    initial_surface = await tk.freeze_execution_surface()
    runtime = _make_runtime(ppl_env, tk, connected_keys={"internet_search"}, allowed_skill_dirs=[])

    plugin_activation.register_load_plugin(collector, res.deferred_by_slug(), runtime)
    tool = next(t for t in collector if t.name == "load_plugin")
    assert tool is not None

    text = _resp_text(await tool._func(plugin="crawler"))
    assert "已加载" in text and "crawl_url" in text and "crawler-scrape-a1" in text

    basic = tk.tool_groups[0]
    assert len(basic.tools) == 2 and len(runtime["close_list"]) == 1
    assert set(runtime["permission_context"].allow_rules) == {"crawl_url", "crawl_site"}
    assert runtime["permission_registry"].names == frozenset() and len(basic.skills_or_loaders) == 1
    assert runtime["allowed_skill_dirs"] == [str(skill_dir)] and "crawler" in runtime["activated_slugs"]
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

    monkeypatch.setattr("core.chat.compaction.summary._summarize", fake_summary)
    with ppl_env.Session() as db:
        ChatService(db).add_message(CHAT, "user", "earlier context " * 20000)
        ChatService(db).add_message(CHAT, "assistant", "Earlier response.")
        ChatService(db).add_message(CHAT, "user", "compact after plugin load")
    assert await compaction.run_post_turn_compaction(CHAT, budget_inputs=_compaction_budget_inputs(budget_agent, 4096))
    with ppl_env.Session() as db:
        estimate = ChatService(db).get_latest_compaction_checkpoint(CHAT).extra_data["replacement_manifest"]["budget_estimate"]
    assert estimate["tool_schema_tokens"] > 0
    assert estimate["system_prompt_tokens"] > compaction.C.approx_token_count("base system prompt")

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
    assert "crawler" in runtime["activated_slugs"] and plugin_loader.load_activated_plugin_slugs(CHAT) == []


def test_env_kill_switch(monkeypatch):
    monkeypatch.setenv("PLUGIN_PROGRESSIVE_LOADING", "false")
    assert plugin_loader.progressive_plugin_loading_enabled() is False
    monkeypatch.delenv("PLUGIN_PROGRESSIVE_LOADING", raising=False)
    assert plugin_loader.progressive_plugin_loading_enabled() is True


def test_pre_turn_compaction_inputs_match_the_service_signature():
    from inspect import signature
    from core.agent_runtime.budget import _pre_turn_compaction_inputs
    from core.chat.compaction.service import maybe_run_pre_turn_compaction

    agent = SimpleNamespace(
        model=SimpleNamespace(model="model-a"),
        state=SimpleNamespace(model_name="model-a", model_provider_id="provider-a"),
        _jx_compaction_system_prompt="system",
        _jx_compaction_tool_schemas=[],
    )
    kwargs = _pre_turn_compaction_inputs(agent, 4096, "model-a")
    signature(maybe_run_pre_turn_compaction).bind("chat-1", [{"role": "user", "content": "hello"}], run_id="run-1", **kwargs)
    assert kwargs["model_name"] == "model-a" and kwargs["context_window"] == 4096 and "model_provider_id" not in kwargs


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
