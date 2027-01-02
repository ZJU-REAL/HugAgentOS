"""Execution switches read from system config: code capability, turbo mode, planning."""
from __future__ import annotations
from core.foundation.config.constants import DEFAULT_TURBO_MAX_ITERS, DEFAULT_TURBO_MCP_SERVER_IDS, DEFAULT_TURBO_MCP_SERVER_IDS_SEED
from core.foundation.config.store import system_config
from core.foundation.config.store.intent_router_options import id_list, truthy


def _get(key: str, default: str) -> str | None:
    return system_config.SystemConfigService.get_instance().get(key, default)


def _switch(key: str, default: str, *, on_error: bool) -> bool:
    try:
        return truthy(_get(key, default))
    except Exception:  # noqa: BLE001
        return on_error


def _ids(key: str, default: str = "") -> tuple[str, ...]:
    """逗号分隔的 id 列表；配置层异常时按「没配」处理。"""
    try:
        return id_list(_get(key, default) or default)
    except Exception:  # noqa: BLE001
        return ()


def code_capability_enabled() -> bool:
    """Master switch for the main agent's code execution capability; off on config-layer errors.

    Sole authority = the Config console value (no env fallback), effective ≤30s after saving. The
    agent factory and the prompt_management preview both read it here, so they cannot disagree.
    """
    return _switch("sandbox.code_capability_enable", "false", on_error=False)


def turbo_mcp_server_ids() -> frozenset[str]:
    """极速模式装配的 MCP server 集合（运行时唯一真源）。

    刻意不与能力目录（catalog）的启停求交集——极速模式的工具面是独立的产品契约。
    配置异常或解析为空时回退到内置检索三件套。
    """
    return frozenset(_ids("turbo.mcp_server_ids", DEFAULT_TURBO_MCP_SERVER_IDS_SEED)) or DEFAULT_TURBO_MCP_SERVER_IDS


def turbo_skill_ids() -> tuple[str, ...]:
    """极速模式装配的技能集合（``AdminSkill.skill_id`` / 内置技能 id 列表）。

    与用户本轮显式呼唤的技能合并去重。默认空——此时系统提示词里也不出现技能清单。
    """
    return _ids("turbo.skill_ids")


def turbo_plugin_ids() -> tuple[str, ...]:
    """极速模式装配的插件集合（``InstalledPlugin.install_id`` 列表）。

    装配时由 core.agent.assembly 展开成组件技能 / MCP，与 ``turbo.mcp_server_ids`` 合并去重。
    """
    return _ids("turbo.plugin_ids")


def turbo_manual_invoke_enabled() -> bool:
    """极速模式下是否允许显式呼唤（斜杠技能 / @子智能体 / 插件）临时装配。"""
    return _switch("turbo.manual_invoke_enable", "true", on_error=True)


def turbo_max_iters() -> int:
    """极速模式的 ReAct 迭代硬上限（最小 2，防止配错把回答轮也掐掉）。"""
    try:
        return max(2, int(str(_get("turbo.max_iters", str(DEFAULT_TURBO_MAX_ITERS))).strip()))
    except Exception:  # noqa: BLE001
        return DEFAULT_TURBO_MAX_ITERS


def auto_plan_entry_enabled() -> bool:
    """Master switch for the main agent's in-conversation plan tracker (the update_plan tool).

    On by default. Off on config-layer errors: the tool is not registered and the user can
    still click "Plan mode".
    """
    return _switch("chat.auto_plan_entry_enable", "true", on_error=False)
