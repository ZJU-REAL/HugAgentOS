"""agent-manager plugin self-contained tests: plugin persistence + all 8 MCP verbs end to end."""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

import core.foundation.auth.capabilities as caps
from core.capabilities.agents import service as agent_service
import core.foundation.db.engine as dbe
from core.capabilities.catalog.resolver import invalidate_capability_cache, resolve_all_runtime_enabled
from core.capabilities.plugins import management as ps
from core.foundation.db.models import AdminMcpServer, AdminSkill, InstalledPlugin, UserAgent
from extensions.mcp_servers.agent_manager_mcp import impl, server
from tests.db_support import session_factory, share_factory

OWNER = "am_test_user"
OTHER = "am_other_user"


def _allow(monkeypatch, flags):
    """The capabilities both the tool and the agent service see."""
    for module in (caps, agent_service):
        monkeypatch.setattr(module, "resolve_user_capabilities", lambda db, uid: flags)


@pytest.fixture()
def am_env(tmp_path, monkeypatch):
    """Bind SessionLocal to an isolated sqlite file DB; allow capabilities."""
    engine = create_engine(f"sqlite:///{tmp_path}/am.db")
    dbe.Base.metadata.create_all(engine)
    TestSession = session_factory(engine)
    share_factory(monkeypatch, TestSession)
    _allow(
        monkeypatch,
        {"can_add_agent": True, "can_install_market_agent": True, "can_import_plugin": True, "can_install_market_plugin": True, "can_add_skill": True},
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
        served = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
        assert {tool["name"] for tool in mcp.tools_json} == served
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


def test_binding_ids_are_deduped_replaced_and_capped(am_env):
    agent_id = _create(skill_ids=["a", " a ", "b", "", "b"])["agent"]["agent_id"]
    assert _agent_row(am_env, agent_id).skill_ids == ["a", "b"]
    impl.edit_agent(user_id=OWNER, agent_ref=agent_id, skill_ids=["c"])
    assert _agent_row(am_env, agent_id).skill_ids == ["c"]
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
    _allow(monkeypatch, {"can_add_agent": False})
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


def test_install_market_agent_then_owned_by_me(am_env):
    assert impl.search_agent_market(user_id=OWNER, query="__no_such_agent__")["count"] == 0
    assert not impl.install_market_agent(user_id=OWNER, slug="__nope__")["ok"]
    slug = impl.search_agent_market(user_id=OWNER)["agents"][0]["slug"]
    res = impl.install_market_agent(user_id=OWNER, slug=slug)
    assert res["ok"] and res["agent_id"]
    mine = impl.list_my_agents(user_id=OWNER)
    assert mine["count"] == 1 and mine["agents"][0]["from_market"] == slug
    row = _agent_row(am_env, res["agent_id"])
    assert row.owner_type == "user" and row.user_id == OWNER


def test_submit_agent_to_market_creates_pending_submission(am_env):
    res = impl.submit_agent_to_market(user_id=OWNER, agent_id=_create()["agent"]["agent_id"], category="职场办公", summary="周报", note="请审核")
    assert res["ok"] and res["status"] == "pending" and "审核" in res["message"]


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
