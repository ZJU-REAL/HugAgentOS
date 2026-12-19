"""agent-manager plugin self-contained tests: plugin persistence + all 8 MCP verbs end to end."""

import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

import core.auth.capabilities as caps
import core.db.engine as dbe
from core.capabilities.catalog.resolver import invalidate_capability_cache, resolve_all_runtime_enabled
from core.capabilities.plugins import management as ps
from core.db.models import AdminMcpServer, AdminSkill, InstalledPlugin, UserAgent
from extensions.mcp_servers.agent_manager_mcp import impl, server
from tests.db_support import session_factory, share_factory

OWNER = "am_test_user"
OTHER = "am_other_user"
BUNDLE_DIR = Path(__file__).resolve().parents[1] / "extensions/plugins" / "marketplace" / "agent-manager"


@pytest.fixture()
def am_env(tmp_path, monkeypatch):
    """Bind SessionLocal to an isolated sqlite file DB; allow capabilities."""
    engine = create_engine(f"sqlite:///{tmp_path}/am.db")
    dbe.Base.metadata.create_all(engine)
    TestSession = session_factory(engine)
    share_factory(monkeypatch, TestSession)
    monkeypatch.setattr(
        caps, "resolve_user_capabilities",
        lambda db, uid: {"can_add_agent": True, "can_install_market_agent": True, "can_import_plugin": True, "can_install_market_plugin": True, "can_add_skill": True},
    )
    return SimpleNamespace(engine=engine, Session=TestSession)


def _create(**kw):
    return impl.create_agent(**{
        "user_id": OWNER, "name": "周报助手", "description": "把一周的工作记录整理成周报初稿。",
        "system_prompt": "角色：你是周报助手。不做什么：不替用户拍板。", **kw,
    })


def _agent_row(am_env, agent_id):
    with am_env.Session() as db:
        return db.query(UserAgent).filter(UserAgent.agent_id == agent_id).first()


def test_bundle_manifest_is_wellformed():
    manifest = json.loads((BUNDLE_DIR / "plugin.json").read_text(encoding="utf-8"))
    mcp_json = json.loads((BUNDLE_DIR / "mcp.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "agent-manager"
    ext_mcp = manifest["extensions"]["org.hugagent"]["mcp"]
    assert set(ext_mcp) == set(mcp_json["mcpServers"]), "扩展段的服务名必须与 mcp.json 一一对应"
    assert mcp_json["mcpServers"]["agent_manager"]["url"] == "http://mcp:9115/mcp"
    declared = {t["name"] for t in ext_mcp["agent_manager"]["tools"]}
    actual = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert declared == actual and len(actual) == 8
    assert (BUNDLE_DIR / "skills" / "agent-designer" / "SKILL.md").is_file()


def test_routing_description_is_short_and_disambiguating():
    for bundle, obj_word, siblings in (
        (BUNDLE_DIR, "智能体", ("skill-manager", "plugin-manager")),
        (BUNDLE_DIR.parent / "plugin-manager", "插件", ("skill-manager", "agent-manager")),
    ):
        desc = json.loads((bundle / "plugin.json").read_text(encoding="utf-8"))["description"]
        name = bundle.name
        assert len(desc) <= 160, f"{name} 路由描述 {len(desc)} 字，太长（它每轮都在提示词里）"
        assert obj_word in desc, f"{name} 没点明管的是「{obj_word}」"
        assert "用户说" in desc, f"{name} 没写用户会怎么说——路由就是靠匹配用户原话"
        for sib in siblings:
            assert sib in desc, f"{name} 没跟 {sib} 做消歧，三个管理插件会串台"
        assert "装上后" not in desc, f"{name} 残留「装上后……」自指废话"
        assert "在对话里用自然语言" not in desc, f"{name} 残留套话开头，占字数不提供路由信息"


def test_port_is_registered():
    from extensions.mcp_servers._ports import PORTS, package_name
    assert PORTS["agent_manager"] == 9115
    assert package_name("agent_manager") == "agent_manager_mcp"


def test_install_plugin_creates_rows_and_is_agent_visible(am_env):
    with am_env.Session() as db:
        assert ps.install_plugin(db, "agent-manager", owner_user_id=OWNER, created_by=OWNER).get("install_id")
    with am_env.Session() as db:
        skills = db.query(AdminSkill).filter(AdminSkill.source_plugin == "agent-manager").all()
        mcps = db.query(AdminMcpServer).filter(AdminMcpServer.source_plugin == "agent-manager").all()
        plugin = db.query(InstalledPlugin).filter(InstalledPlugin.slug == "agent-manager").first()
        assert len(skills) == 1 and skills[0].owner_user_id == OWNER and len(mcps) == 1
        mcp = mcps[0]
        assert (mcp.owner_user_id, mcp.transport, mcp.url, mcp.is_enabled, len(mcp.tools_json)) == (OWNER, "streamable_http", "http://mcp:9115/mcp", True, 8)
        assert plugin is not None
        invalidate_capability_cache()
        enabled_skills, _agents, enabled_mcps = resolve_all_runtime_enabled(db, OWNER)
        assert skills[0].skill_id in (enabled_skills or []) and mcp.server_id in (enabled_mcps or [])


def test_create_list_edit_delete_loop(am_env):
    res = _create()
    assert res["ok"], res
    agent_id = res["agent"]["agent_id"]
    assert agent_id.startswith("ua_")
    listed = impl.list_my_agents(user_id=OWNER)
    assert listed["ok"] and listed["count"] == 1
    assert listed["agents"][0]["agent_id"] == agent_id and listed["agents"][0]["name"] == "周报助手"
    edited = impl.edit_agent(user_id=OWNER, agent_ref=agent_id, system_prompt="角色：你是周报助手。语气正式。")
    assert edited["ok"] and edited["changed"] == ["system_prompt"]
    row = _agent_row(am_env, agent_id)
    assert row.system_prompt == "角色：你是周报助手。语气正式。" and row.name == "周报助手"
    assert row.owner_type == "user" and row.user_id == OWNER
    deleted = impl.delete_agent(user_id=OWNER, agent_ref="周报助手")
    assert deleted["ok"], deleted
    assert impl.list_my_agents(user_id=OWNER)["count"] == 0


def test_create_rejects_missing_core_fields(am_env):
    for kw in ({"name": "", "description": "x", "system_prompt": "y"},
               {"name": "x", "description": "", "system_prompt": "y"},
               {"name": "x", "description": "y", "system_prompt": "  "}):
        assert not impl.create_agent(user_id=OWNER, **kw)["ok"]
    assert impl.list_my_agents(user_id=OWNER)["count"] == 0


def test_edit_requires_at_least_one_field(am_env):
    res = impl.edit_agent(user_id=OWNER, agent_ref=_create()["agent"]["agent_id"])
    assert not res["ok"] and "没有要改的内容" in res["message"]


def test_bindings_are_replaced_not_appended(am_env):
    agent_id = _create(skill_ids=["a", "b"])["agent"]["agent_id"]
    impl.edit_agent(user_id=OWNER, agent_ref=agent_id, skill_ids=["c"])
    assert _agent_row(am_env, agent_id).skill_ids == ["c"]


def test_binding_ids_are_deduped_and_capped(am_env):
    res = _create(skill_ids=["a", " a ", "b", "", "b"])
    assert res["ok"] and _agent_row(am_env, res["agent"]["agent_id"]).skill_ids == ["a", "b"]
    too_many = impl.create_agent(user_id=OWNER, name="超绑", description="d", system_prompt="p", skill_ids=[f"s{i}" for i in range(200)])
    assert not too_many["ok"] and "最多绑" in too_many["message"]


def test_ambiguous_ref_returns_candidates_instead_of_guessing(am_env):
    _create(name="报告助手A")
    _create(name="报告助手B")
    for res in (impl.delete_agent(user_id=OWNER, agent_ref="报告助手"), impl.edit_agent(user_id=OWNER, agent_ref="报告助手", description="改")):
        assert not res["ok"] and res.get("need_clarification") is True and len(res["candidates"]) == 2
    assert impl.list_my_agents(user_id=OWNER)["count"] == 2


def test_cannot_touch_other_users_agents(am_env):
    mine = _create()["agent"]["agent_id"]
    assert impl.list_my_agents(user_id=OTHER)["count"] == 0
    assert not impl.delete_agent(user_id=OTHER, agent_ref=mine)["ok"]
    assert not impl.edit_agent(user_id=OTHER, agent_ref=mine, description="hijack")["ok"]
    assert _agent_row(am_env, mine) is not None


def test_admin_agents_are_not_listed_as_mine(am_env):
    from core.capabilities.agents.edition import UserAgentService
    with am_env.Session() as db:
        UserAgentService(db).create(user_id=None, operator_name="admin", owner_type="admin", data={"name": "管理员下发", "description": "d", "system_prompt": "p"})
    assert impl.list_my_agents(user_id=OWNER)["count"] == 0, "管理员下发的智能体不该出现在「我的智能体」里"


def test_write_verbs_blocked_without_capability(am_env, monkeypatch):
    agent_id = _create()["agent"]["agent_id"]
    monkeypatch.setattr(caps, "resolve_user_capabilities", lambda db, uid: {"can_add_agent": False})
    for res in (
        impl.create_agent(user_id=OWNER, name="n", description="d", system_prompt="p"),
        impl.edit_agent(user_id=OWNER, agent_ref=agent_id, description="d2"),
        impl.delete_agent(user_id=OWNER, agent_ref=agent_id),
    ):
        assert not res["ok"] and "can_add_agent" in res["message"]
    assert impl.list_my_agents(user_id=OWNER)["ok"]


def test_missing_user_header_is_refused(am_env):
    for res in (
        impl.list_my_agents(user_id=""),
        impl.create_agent(user_id="", name="n", description="d", system_prompt="p"),
        impl.delete_agent(user_id="", agent_ref="x"),
        impl.search_agent_market(user_id=""),
    ):
        assert not res["ok"] and "用户身份" in res["message"]


def test_list_bindable_capabilities_shape(am_env):
    res = impl.list_bindable_capabilities(user_id=OWNER)
    assert res["ok"], res
    for key in ("skills", "mcp_servers", "plugins", "kb_spaces"):
        assert isinstance(res[key], list)


def test_search_agent_market_lists_preset_bundles(am_env):
    res = impl.search_agent_market(user_id=OWNER)
    assert res["ok"] and res["count"] > 0, "仓库自带的预置子智能体应当能被搜到"
    assert {"slug", "name", "installed"} <= set(res["agents"][0])
    assert impl.search_agent_market(user_id=OWNER, query="__no_such_agent__")["count"] == 0


def test_install_market_agent_then_owned_by_me(am_env):
    slug = impl.search_agent_market(user_id=OWNER)["agents"][0]["slug"]
    res = impl.install_market_agent(user_id=OWNER, slug=slug)
    assert res["ok"] and res["agent_id"]
    mine = impl.list_my_agents(user_id=OWNER)
    assert mine["count"] == 1 and mine["agents"][0]["from_market"] == slug
    row = _agent_row(am_env, res["agent_id"])
    assert row.owner_type == "user" and row.user_id == OWNER


def test_install_unknown_market_slug_fails_cleanly(am_env):
    res = impl.install_market_agent(user_id=OWNER, slug="__nope__")
    assert not res["ok"] and res["message"].startswith("❌")


def test_submit_agent_to_market_creates_pending_submission(am_env):
    res = impl.submit_agent_to_market(user_id=OWNER, agent_id=_create()["agent"]["agent_id"], category="职场办公", summary="周报", note="请审核")
    assert res["ok"] and res["status"] == "pending" and "审核" in res["message"]


def test_submit_rejects_wrong_category_and_lists_valid_ones(am_env):
    res = impl.submit_agent_to_market(user_id=OWNER, agent_id=_create()["agent"]["agent_id"], category="办公效率")
    assert not res["ok"] and "通用助手" in res["message"] and res["valid_categories"] == impl.valid_categories()


def test_tool_description_lists_the_real_categories():
    cats_list = impl.valid_categories()
    assert len(cats_list) == 9
    manifest = json.loads((BUNDLE_DIR / "plugin.json").read_text(encoding="utf-8"))
    tools = manifest["extensions"]["org.hugagent"]["mcp"]["agent_manager"]["tools"]
    desc = next(t["description"] for t in tools if t["name"] == "submit_agent_to_market")
    doc = server.submit_agent_to_market.__doc__ or ""
    for c in cats_list:
        assert c in desc, f"plugin.json 的工具描述漏了分类「{c}」"
        assert c in doc, f"server docstring 漏了分类「{c}」"


def test_submit_rejects_agent_not_mine(am_env):
    assert not impl.submit_agent_to_market(user_id=OTHER, agent_id=_create()["agent"]["agent_id"])["ok"]


def test_server_tools_forward_user_header(am_env, monkeypatch):
    captured = {}
    def _fake_list(*, user_id):
        captured["user_id"] = user_id
        return {"ok": True, "agents": [], "count": 0, "message": ""}
    monkeypatch.setattr(server.impl, "list_my_agents", _fake_list)
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers={"x-current-user-id": OWNER})))
    asyncio.run(server.list_my_agents(ctx=ctx))
    assert captured["user_id"] == OWNER
    captured.clear()
    asyncio.run(server.list_my_agents(ctx=None))
    assert captured["user_id"] == ""


def test_every_server_tool_is_async_and_documented():
    tools = asyncio.run(server.mcp.list_tools())
    assert len(tools) == 8
    for t in tools:
        fn = getattr(server, t.name)
        assert inspect.iscoroutinefunction(fn), f"{t.name} 必须是 async"
        assert (fn.__doc__ or "").strip(), f"{t.name} 缺 docstring（它就是模型看到的工具描述）"
