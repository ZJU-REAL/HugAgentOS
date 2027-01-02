"""What the request names: the chat mode, the enabled capabilities, the project, the agent addressed directly."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import core.capabilities.agents.builtin as builtin_agents
import core.capabilities.agents.edition as agents_edition
import core.capabilities.catalog.resolver as catalog_resolver
import core.workspace.projects.edition as project_scope
from core.chat.modes.service import ChatModeService
from core.foundation.db import engine as db_engine

logger = logging.getLogger(__name__)

_PROJECT_CTX_KEYS = (
    "project_id",
    "project_api_scope",
    "project_name",
    "project_instructions",
    "project_init",
    "project_folder_name",
    "project_folder_kind",
    "project_folder_id",
    # Desktop local project — needed so the prompt renders the local-mode section
    # with the real host folder path instead of the cloud /workspace section.
    "project_kind",
    "project_is_local",
    "project_local_path",
    "project_local_slug",
) + project_scope.edition_project_context_keys()


def resolve_mode_spec(context: dict):
    """从 context 解析这段对话的模式装配契约。

    线上字段是 ``mode_slug``；老客户端只发 ``chat_mode='turbo'``，按极速模式解析，
    所以升级期间新旧前端都能跑。解析失败返回 None（= 标准模式，不收窄）。
    智能路由（``mode_slug=auto``）识别出的模式写在 ``routed_mode_slug``，优先于它。
    """
    slug = (
        str(context.get("routed_mode_slug", "") or "").strip()
        or str(context.get("mode_slug", "") or "").strip()
    )
    if not slug and str(context.get("chat_mode", "") or "").lower() == "turbo":
        slug = "turbo"
    if not slug:
        return None
    try:
        with db_engine.SessionLocal() as db:
            return ChatModeService(db).resolve(slug, str(context.get("user_id", "") or "") or None)
    except Exception:  # noqa: BLE001 — 模式是增强不是边界，解析炸了也要让对话跑起来
        logger.warning("[workflow] 模式解析失败 slug=%s，按标准模式继续", slug, exc_info=True)
        return None


def enabled_capability_ids(context: Dict[str, Any], *, absent: Any = ()) -> Dict[str, Any]:
    """The skills, connectors and knowledge bases the request carries; ``absent`` for a missing list."""
    listed = {
        "enabled_skill_ids": catalog_resolver.enabled_ids_from_context(context, "enabled_skills"),
        "enabled_mcp_ids": catalog_resolver.enabled_ids_from_context(context, "enabled_mcps"),
        "enabled_kb_ids": catalog_resolver.enabled_ids_from_context(context, "enabled_kbs"),
    }
    fallback = None if absent is None else list(absent)
    return {key: fallback if ids is None else ids for key, ids in listed.items()}


def extract_project_ctx(context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract project-related fields from the workflow context. Returns None when there is no project_id."""
    if not context.get("project_id"):
        return None
    return {k: context.get(k) for k in _PROJECT_CTX_KEYS}


def direct_agent_id_from_context(context: Dict[str, Any]) -> Optional[str]:
    """Return the target only for a persistent dedicated sub-agent chat.

    A per-turn @mention must stay on the main-model stream so it produces a
    genuine ``call_subagent`` tool call instead of silently bypassing the
    parent model's reasoning and streaming lifecycle.
    """
    value = context.get("agent_id")
    return str(value) if value else None


def load_direct_user_agent(
    agent_id: str,
    user_id: str,
    parent_runtime: Optional[Dict[str, Any]] = None,
):
    """Load a built-in profile or detach a complete custom-agent configuration."""
    builtin_spec = builtin_agents.get_builtin_subagent(agent_id)
    if builtin_spec is not None:
        return builtin_agents.build_builtin_runtime_profile(builtin_spec, parent_runtime)

    with db_engine.SessionLocal() as db:
        user_agent = agents_edition.UserAgentService(db).get_raw_by_id(agent_id, user_id=user_id)
        # Eagerly load every relationship/config field consumed after the DB
        # session closes. SQLAlchemy expires lazy relationships on close.
        _ = user_agent.mcp_server_ids, user_agent.skill_ids, user_agent.kb_ids
        _ = user_agent.system_prompt, user_agent.model_provider_id
        _ = user_agent.max_iters, user_agent.temperature, user_agent.max_tokens
        _ = user_agent.timeout, user_agent.extra_config
        return user_agent
