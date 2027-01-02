"""Build execution context and persisted user-message metadata."""

from dataclasses import dataclass, replace
from typing import Any, Dict, List, Mapping, Optional

import core.chat.context as chat_context
import core.foundation.db.engine as db_engine
from core.chat.admission import session_context
from core.chat.constants import INIT_COMMANDS
from core.chat.context import RuntimeContext
from core.chat.messages import rendering
from core.chat.schemas import ChatRequest
from core.chat.sessions import references
from core.foundation.auth import capabilities
from core.foundation.infra.exceptions import ServiceUnavailableError
from core.foundation.infra.logging import get_logger
from core.ontology import policy as ontology_policy
from core.ontology.enforcement import runtime_policy
from core.workspace.projects import edition as project_edition
from core.workspace.sandbox.permissions.approval import normalize_approval_mode
from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = get_logger(__name__)


def _optional_id_list(raw: Optional[list]) -> Optional[List[str]]:
    """Clean an id list; None stays None so downstream falls back to catalog defaults."""
    return None if raw is None else session_context.clean_id_list(raw)


@dataclass(frozen=True)
class TurnPreferences:
    """The user's switches that decide what one turn may read, remember and do unasked."""

    memory_enabled: bool = False
    memory_write_enabled: bool = False
    reranker_enabled: bool = False
    ontology_enabled: bool = False
    ontology_pack_ids: Optional[List[str]] = None
    approval_mode: Optional[str] = None

    @classmethod
    def of(cls, settings: Mapping[str, Any], *, scoped: bool = False) -> "TurnPreferences":
        """*scoped*: an agent API call never uses its owner's memory or ontology checks."""
        return cls(
            memory_enabled=bool(settings.get("memory_enabled", False)) and not scoped,
            memory_write_enabled=bool(settings.get("memory_write_enabled", False)) and not scoped,
            reranker_enabled=bool(settings.get("reranker_enabled", False)),
            ontology_enabled=bool(settings.get("ontology_enabled", False)) and not scoped,
            ontology_pack_ids=settings.get("ontology_pack_ids") or None,
            approval_mode=settings.get("tool_approval_mode"),
        )


def _project_context(
    request: ChatRequest, user_id: str, preferences: TurnPreferences
) -> tuple[Dict[str, Any], TurnPreferences]:
    """The project's part of the context; a project also decides about memory for its chats.

    Project metadata is edition-owned; the shared chat path consumes only the
    returned context map and never imports organization models.
    """
    project_id = request.project_id
    context: Dict[str, Any] = {
        "project_id": project_id,
        "project_init": request.message.strip() in INIT_COMMANDS,
        "project_name": None,
        "project_instructions": None,
        "project_folder_name": None,
        "project_folder_kind": None,
        "project_folder_id": None,
    }
    if not project_id:
        return context, preferences
    try:
        with db_engine.SessionLocal() as db:
            resolved = project_edition.build_project_ctx(db, project_id)
            if resolved:
                context.update(resolved)
                preferences = replace(
                    preferences,
                    memory_enabled=bool(context.pop("_memory_enabled", True)),
                    memory_write_enabled=bool(context.pop("_memory_write_enabled", True)),
                )
                if not capabilities.user_has_capability(db, str(user_id), "can_use_memory"):
                    preferences = replace(
                        preferences, memory_enabled=False, memory_write_enabled=False
                    )
    except HTTPException:
        raise
    except Exception:
        logger.warning("[chat] project ctx lookup failed for %s", project_id, exc_info=True)
    return context, preferences


def _ontology_runtime(
    request: ChatRequest, user_id: str, preferences: TurnPreferences
) -> tuple[bool, Dict[str, Any]]:
    """Whether answers are checked against the ontology, and the policy that checks them."""
    if not preferences.ontology_enabled:
        return False, runtime_policy.disabled_ontology_runtime()
    try:
        with db_engine.SessionLocal() as db:
            if not ontology_policy.user_can_use_ontology_validation(db, user_id):
                return False, runtime_policy.disabled_ontology_runtime()
            return runtime_policy.build_ontology_runtime_for_preference(
                enabled=True,
                task=request.message,
                db=db,
                pack_ids=preferences.ontology_pack_ids or None,
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("[ontology] failed to build runtime policy")
        raise ServiceUnavailableError(
            "本体校验已开启，但运行时策略暂时不可用；为避免绕过校验，本次请求已停止"
        ) from exc


def build_ctx(
    request: ChatRequest,
    db_user_id: str,
    enabled_skills,
    enabled_agents,
    enabled_mcps,
    preferences: TurnPreferences = TurnPreferences(),
    *,
    model_provider_id: Optional[str] = None,
    actual_model_name: Optional[str] = None,
) -> RuntimeContext:
    """The runtime context of a turn a person or an API client asked for."""
    # Explicit selection is a per-turn addition to the user's default assembly.
    # Authorization was already checked by resolve_explicit_capability_invocation.
    explicit_skill_ids = [
        item
        for item in [request.skill_id, *request._resolved_skill_ids]
        if isinstance(item, str) and item.strip()
    ]
    if explicit_skill_ids:
        enabled_skills = sorted(set(enabled_skills or []) | set(explicit_skill_ids))
    if request._resolved_mcp_ids:
        enabled_mcps = sorted(set(enabled_mcps or []) | {m for m in request._resolved_mcp_ids if m})
    attachments = [a.model_dump() for a in request.attachments] if request.attachments else []
    # When chat_mode is not explicitly given, default to "thinking: medium"
    chat_mode = request.chat_mode or "medium"
    project_ctx, preferences = _project_context(request, db_user_id, preferences)
    memory_scope_user_id = project_ctx.pop("memory_scope_user_id", None)
    ontology_enabled, ontology_runtime = _ontology_runtime(request, db_user_id, preferences)
    return {
        "model_name": actual_model_name or request.model_name,
        "model_provider_id": model_provider_id or "",
        "user_id": db_user_id,
        "chat_id": request.chat_id,
        "workspace_id": f"project:{request.project_id}" if request.project_id else "default",
        "memory_scope_user_id": memory_scope_user_id,
        "enable_thinking": chat_mode not in ("fast", "turbo"),
        "chat_mode": chat_mode,
        "mode_slug": request.mode_slug or "",
        "uploaded_files": attachments,
        "historical_files": chat_context.collect_historical_attachments(
            chat_id=request.chat_id,
            user_id=db_user_id,
            exclude_file_ids={a.get("file_id") for a in attachments if a.get("file_id")},
        ),
        "memory_enabled": preferences.memory_enabled,
        "memory_write_enabled": preferences.memory_write_enabled,
        "reranker_enabled": preferences.reranker_enabled,
        "approval_mode": normalize_approval_mode(preferences.approval_mode),
        "ontology_enabled": ontology_enabled,
        "ontology_runtime": ontology_runtime,
        "enabled_skills": _optional_id_list(enabled_skills),
        "enabled_agents": _optional_id_list(enabled_agents),
        "enabled_mcps": _optional_id_list(enabled_mcps),
        "enabled_kbs": _optional_id_list(request.enabled_kbs),
        **_invocation_context(request),
        "plan_chat": request.plan_chat,
        "workflow_chat": request.workflow_chat,
        "site_chat": request.site_chat,
        **project_ctx,
    }


def _invocation_context(request: ChatRequest) -> RuntimeContext:
    """What this turn names explicitly: an agent, a skill, a connector or a plugin."""
    return {
        "agent_id": request.agent_id,
        "mention_agent_id": request.mention_agent_id,
        # A persistent child-agent conversation is the only direct route.
        # Per-turn @mentions stay on the normal main-model stream so the model
        # emits a real call_subagent tool call (with thinking and token deltas).
        "direct_agent_id": request.agent_id,
        "direct_agent_source": "dedicated_chat" if request.agent_id else None,
        "skill_id": request.skill_id,
        "skill_name": request.skill_name,
        "skill_ids": request._resolved_skill_ids or None,
        "mcp_ids": request._resolved_mcp_ids or None,
        # Keep the plugin's authoritative component set separate from other
        # explicitly selected capabilities. The runtime uses these fields to
        # prove that the plugin itself was used, not merely some connector that
        # happened to be selected in the same turn.
        "plugin_skill_ids": request._resolved_plugin_skill_ids or None,
        "plugin_mcp_ids": request._resolved_plugin_mcp_ids or None,
        "connector_id": request.connector_id,
        "connector_name": request.connector_name,
        "plugin_name": request.plugin_name,
        "plugin_id": request.plugin_id,
    }


# Request fields stored on the user message as they are, when the turn has them.
_INVOCATION_FIELDS = (
    "skill_id",
    "skill_name",
    "connector_id",
    "connector_name",
    "plugin_name",
    "plugin_id",
    "mention_name",
)


def build_user_extra_data(
    request: ChatRequest,
    model_provider_id: Optional[str] = None,
) -> Dict[str, Any]:
    extra: Dict[str, Any] = {
        "timestamp": chat_context.now_iso(),
        **request.model_dump(include={"mode_slug", "chat_mode"}, exclude_none=True),
    }
    if model_provider_id:
        extra["model_provider_id"] = model_provider_id
    if request.attachments:
        upload_meta = [
            {
                "name": a.name,
                "mime_type": a.mime_type,
                "file_id": a.file_id,
                "download_url": f"/files/{a.file_id}",
            }
            for a in request.attachments
            if a.file_id
        ]
        if upload_meta:
            extra["attachments"] = upload_meta
    if request.quoted_follow_up:
        extra["quoted_follow_up"] = request.quoted_follow_up.model_dump()
    if getattr(request, "_resolved_reference_cards", None):
        extra["referenced_chats"] = list(request._resolved_reference_cards)
    if request.agent_id:
        extra["agent_id"] = request.agent_id
        if request._resolved_agent_profile:
            extra["agent_profile"] = request._resolved_agent_profile
    for name in _INVOCATION_FIELDS:
        if value := getattr(request, name):
            extra[name] = value
    if request.mention_agent_id:
        extra["mention_agent_id"] = request.mention_agent_id
        if request._resolved_mention_agent_profile:
            extra["mention_agent_profile"] = request._resolved_mention_agent_profile
    return extra


def resolve_reference_block(db: Session, request: ChatRequest, user_id: str) -> str:
    """解析本轮引用的历史会话，返回拼进用户消息的名片文本。

    名片按当前用户的权限现查，并挂回 ``request`` 上，随后与用户消息一起落库——历史重放
    时照这份快照渲染，模型看到的和当时看到的是同一份。
    """
    cards = references.resolve_reference_cards(
        db, user_id, getattr(request, "referenced_chats", None)
    )
    request._resolved_reference_cards = cards
    return rendering.render_reference_block(cards)
