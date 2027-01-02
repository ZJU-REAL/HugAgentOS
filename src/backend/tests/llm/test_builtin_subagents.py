import pytest
from api.personal_agents import AgentCreateRequest, AgentUpdateRequest
from core.agent.subagents.prompts import build_subagent_prompt_section
from core.capabilities.agents.builtin import (
    BUILTIN_SUBAGENTS,
    build_builtin_runtime_profile,
    effective_builtin_capabilities,
    get_builtin_subagent,
    list_builtin_subagents,
    merge_builtin_subagents,
    refresh_builtin_subagents,
)
from core.capabilities.constants import AGENT_DESCRIPTION_MAX_LENGTH
from core.foundation.auth.accounts.users import UserService
from core.foundation.db.models import UserShadow
from pydantic import ValidationError

_BUILTIN = ["builtin.explorer", "builtin.worker", "builtin.reviewer"]
_PARENT = {
    "enabled_mcp_ids": ["internet_search", "automation_task"],
    "enabled_skill_ids": ["docs-writer"],
    "enabled_kb_ids": ["kb-team"],
    "sandbox_tools_enabled": True,
    "code_capability_enabled": True,
}
_CUSTOM = {"agent_id": "custom.risk", "name": "风险分析"}


def _ids(agents):
    return [agent["agent_id"] for agent in agents]


def test_every_role_inherits_but_never_invents_parent_capabilities():
    for spec in BUILTIN_SUBAGENTS:
        assert effective_builtin_capabilities(spec, _PARENT) == {
            "mcp_server_ids": _PARENT["enabled_mcp_ids"],
            "skill_ids": _PARENT["enabled_skill_ids"],
            "kb_ids": _PARENT["enabled_kb_ids"],
        }
    worker = get_builtin_subagent("builtin.worker")
    profile = build_builtin_runtime_profile(worker, {"enabled_mcp_ids": ["internet_search"]})
    assert profile.agent_id == "builtin.worker" and profile.mcp_server_ids == ["internet_search"]
    assert "继承主智能体的完整对话上下文" in profile.system_prompt


def test_refresh_replaces_stale_grants_with_the_parents_final_ones():
    stale = list_builtin_subagents(
        {"enabled_mcp_ids": ["web_fetch", "site_publish"], "enabled_skill_ids": ["stale-skill"]}
    )
    *refreshed, custom = refresh_builtin_subagents([*stale, _CUSTOM], _PARENT)
    assert _ids(refreshed) == _BUILTIN and custom == _CUSTOM
    for agent in refreshed:
        assert agent["mcp_server_ids"] == _PARENT["enabled_mcp_ids"]
        assert agent["skill_ids"] == _PARENT["enabled_skill_ids"]


def test_merge_blocks_reserved_id_shadowing_and_omits_disabled_defaults():
    shadow = {"agent_id": "builtin.worker", "name": "伪造执行员"}
    assert _ids(merge_builtin_subagents([_CUSTOM, shadow])) == [*_BUILTIN, "custom.risk"]
    disabled = {"disabled_agent_ids": {"builtin.worker"}}
    assert _ids(merge_builtin_subagents([shadow], **disabled)) == [_BUILTIN[0], _BUILTIN[2]]

    library = merge_builtin_subagents([], include_disabled=True, include_prompt=True, **disabled)
    assert [agent["is_enabled"] for agent in library] == [True, False, True]
    assert library[1]["owner_type"] == "builtin" and library[1]["system_prompt"].strip()


def test_builtin_switch_is_persisted_per_user_and_defaults_to_enabled(db_session):
    db_session.add(UserShadow(user_id="pref-user", username="Pref", extra_data={}))
    db_session.commit()
    service = UserService(db_session)
    assert service.get_disabled_builtin_subagent_ids("pref-user") == set()
    for enabled, disabled_ids in ((False, {"builtin.reviewer"}), (True, set())):
        service.set_builtin_subagent_enabled("pref-user", "builtin.reviewer", enabled)
        assert service.get_disabled_builtin_subagent_ids("pref-user") == disabled_ids


def test_admin_agent_switch_is_per_user_and_leaves_admin_state_alone(db_session):
    from core.capabilities.agents.edition import UserAgentService
    from core.foundation.db.models import UserAgent

    for uid in ("a", "b"):
        db_session.add(UserShadow(user_id=uid, username=uid, extra_data={}))
    db_session.add(
        UserAgent(
            agent_id="admin-1", owner_type="admin", name="Admin", system_prompt="", is_enabled=True
        )
    )
    db_session.commit()
    service = UserAgentService(db_session)

    def enabled_for(uid):
        return {a["agent_id"]: a["is_enabled"] for a in service.list_for_user(uid)}["admin-1"]

    assert enabled_for("a") is True
    row = service.set_admin_agent_enabled_for_user("admin-1", "a", False)
    assert row["is_enabled"] is enabled_for("a") is False
    assert service.get_by_id("admin-1", user_id="a")["is_enabled"] is False
    assert enabled_for("b") is True
    assert db_session.get(UserAgent, "admin-1").is_enabled is True
    service.set_admin_agent_enabled_for_user("admin-1", "a", True)
    assert enabled_for("a") is True


def _row(section, agent_id):
    return next(line for line in section.splitlines() if line.startswith(f"| {agent_id} |"))


def test_main_prompt_tells_the_router_what_each_role_gets():
    section = build_subagent_prompt_section(list_builtin_subagents(_PARENT))
    assert "子智能体不能再往下委派" in section
    explorer, worker = _row(section, "builtin.explorer"), _row(section, "builtin.worker")
    for row in (explorer, worker):
        assert "MCP：internet_search, automation_task" in row and "技能：docs-writer" in row
    assert "独立简报" in explorer and "不写文件、不落盘" in explorer
    assert "继承主对话" in worker and "需要写入或落盘的任务只交给它" in worker
    assert "Bash" in worker

    bare = build_subagent_prompt_section(
        list_builtin_subagents({"enabled_mcp_ids": ["internet_search"]})
    )
    assert "internet_search" in bare and "docs-writer" not in bare
    assert "Bash；" not in bare and "Read/Edit/Write" not in bare


def test_description_limit_is_shared_by_the_api_and_the_prompt_table():
    ok = "字" * AGENT_DESCRIPTION_MAX_LENGTH
    assert AgentCreateRequest(name="n", description=ok).description == ok
    assert AgentUpdateRequest(description=ok).description == ok
    with pytest.raises(ValidationError):
        AgentUpdateRequest(description=ok + "字")

    agent = {"agent_id": "a1", "name": "长简介", "extra_config": {}}
    agent["description"] = "第一行|带竖线\n第二行" + ok
    cell = _row(build_subagent_prompt_section([agent]), "a1").split(" | ")[2]
    assert "第一行\\|带竖线 第二行" in cell and cell.endswith("…")
    assert len(cell) == AGENT_DESCRIPTION_MAX_LENGTH + 1
