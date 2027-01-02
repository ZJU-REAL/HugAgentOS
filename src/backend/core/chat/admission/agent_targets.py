"""Resolve persistent agents, per-turn mentions and rerun identities."""

import hashlib
from typing import Any, Dict, List, Optional

from core.capabilities.agents.builtin import get_builtin_subagent, merge_builtin_subagents
from core.capabilities.agents.edition import UserAgentService
from core.chat.admission.project_init import resolve_project_init
from core.chat.admission.subagent_routing import (
    ExplicitSubagentCommand,
    may_be_explicit_subagent_command,
    parse_explicit_subagent_command,
)
from core.chat.schemas import ChatRequest
from core.foundation.auth.accounts import users
from core.foundation.db.models import ChatRun, ContentBlock
from fastapi import HTTPException
from sqlalchemy.orm import Session

_MENTION_FORBIDDEN = "无法访问 @ 指定的子智能体"


class _Delegates:
    """The sub-agents this user may call explicitly, switched-off ones included."""

    def __init__(self, db: Session, user_id: str):
        self._user_id = user_id
        self._service = UserAgentService(db)
        self.available: List[Dict[str, Any]] = merge_builtin_subagents(
            self._service.list_for_user(user_id),
            disabled_agent_ids=users.UserService(db).get_disabled_builtin_subagent_ids(user_id),
            include_disabled=True,
        )

    def by_id(self, agent_id: str) -> Optional[Dict[str, Any]]:
        return next((item for item in self.available if item.get("agent_id") == agent_id), None)

    def mentioned(self, agent_id: str) -> Dict[str, Any]:
        if get_builtin_subagent(agent_id) is not None:
            found = self.by_id(agent_id)
            if found is None:
                raise HTTPException(status_code=403, detail=_MENTION_FORBIDDEN)
            return found
        try:
            return self._service.get_by_id(agent_id, user_id=self._user_id)
        except (LookupError, PermissionError) as exc:
            raise HTTPException(status_code=403, detail=_MENTION_FORBIDDEN) from exc

    def id_by_name(self, name: str) -> str:
        matches = [item for item in self.available if item.get("name") == name]
        if not matches:
            raise HTTPException(status_code=403, detail=_MENTION_FORBIDDEN)
        if len(matches) > 1:
            raise HTTPException(
                status_code=409,
                detail="存在同名子智能体，请重新从 @ 列表选择以确定目标",
            )
        return str(matches[0]["agent_id"])


def _resolve_mention(request: ChatRequest, delegates: _Delegates) -> tuple[ChatRequest, str]:
    """Pin the turn's @mention to one agent; returns the request and the text the agent gets."""
    agent_id, name = request.mention_agent_id, request.mention_name
    message = request.message
    if agent_id:
        mentioned = delegates.mentioned(agent_id)
        if name:
            # The prefix carries the name the client displayed, not the resolved one.
            message = _strip_direct_mention_prefix(message, name)
            name = str(mentioned["name"])
        elif command := parse_explicit_subagent_command(message, [mentioned]):
            message = command.task
    elif name:
        agent_id = delegates.id_by_name(name)
        message = _strip_direct_mention_prefix(message, name)
    if agent_id != request.mention_agent_id or (name and name != request.mention_name):
        request = request.model_copy(update={"mention_agent_id": agent_id, "mention_name": name})
    target = delegates.by_id(agent_id) if agent_id else None
    if target is not None:
        request._resolved_mention_agent_profile = str(target.get("profile") or "local")
    return request, message


def resolve_chat_agent_targets(
    db: Session,
    request: ChatRequest,
    user_id: str,
) -> tuple[ChatRequest, Optional[str], str, Optional[ExplicitSubagentCommand]]:
    """Resolve persistent and per-turn direct sub-agent targets.

    ``agent_id`` binds a dedicated sub-agent conversation and is therefore
    persisted on the chat session. ``mention_agent_id`` is an explicit @mention
    delegation for this turn only. Older clients send only ``mention_name``;
    accept that form when it resolves to exactly one accessible agent. A
    personal disabled flag suppresses autonomous discovery, not an explicit
    target selected for this turn.

    A strict natural-language command (``调用「完整名称」子智能体：...``) is
    returned separately as ``explicit_command``. It must not be rewritten to
    ``mention_agent_id``. Both forms remain on the main-model stream and
    constrain its next real tool call to ``call_subagent``. Only a persistent
    ``agent_id`` conversation executes the selected sub-agent directly.
    """
    initialized = resolve_project_init(db, request, user_id)
    if initialized is not None:
        return request, None, initialized, None
    if not (
        request.agent_id
        or request.mention_agent_id
        or request.mention_name
        or may_be_explicit_subagent_command(request.message)
    ):
        return request, None, request.message, None

    delegates = _Delegates(db, user_id)
    persistent_name: Optional[str] = None
    if request.agent_id:
        persistent = delegates.by_id(request.agent_id)
        if persistent is None:
            raise HTTPException(status_code=403, detail="无法访问该子智能体")
        persistent_name = str(persistent["name"])
        request._resolved_agent_profile = str(persistent.get("profile") or "local")

    if not request.mention_agent_id and not request.mention_name:
        command = parse_explicit_subagent_command(request.message, delegates.available)
        return request, persistent_name, command.task if command else request.message, command

    request, message = _resolve_mention(request, delegates)
    return request, persistent_name, message, None


def _strip_direct_mention_prefix(message: str, mention_name: str) -> str:
    """Remove the frontend's display-only ``@name`` prefix before execution."""
    token = f"@{mention_name}"
    rest = message[len(token) :]
    if message.startswith(token) and rest[:1].isspace():
        return rest.lstrip() or message
    return message


def _saved_agent_source_profile(
    db, *, chat_id, user_id, agent_id, user_message_id, assistant_message_id=None
):
    """Read only the identity from a proven old run; never reuse its definition."""
    query = db.query(ChatRun).filter(ChatRun.chat_id == chat_id, ChatRun.user_id == user_id)
    if assistant_message_id:
        query = query.filter(ChatRun.message_id == assistant_message_id)
    else:
        query = query.filter(ChatRun.user_message_id == user_message_id)
    for run in query.order_by(ChatRun.created_at.desc()).limit(32):
        key = (
            "desktop_capability_agent:"
            + hashlib.sha256((str(run.run_id) + ":" + str(agent_id)).encode()).hexdigest()
        )
        row = db.get(ContentBlock, key)
        if row is None:
            continue
        saved = row.payload or {}
        definition = saved.get("definition") or {}
        if (
            saved.get("run_id") != run.run_id
            or saved.get("user_id") != user_id
            or definition.get("agent_id") != agent_id
        ):
            continue
        profile = saved.get("profile") or definition.get("profile") or "local"
        if definition.get("profile", profile) == profile:
            return str(profile)
    return None


def resolve_rerun_agent_targets(
    db, request, user_id, session, user_message, *, assistant_message_id=None
):
    """Restore legacy dedicated chats and recheck each saved source before admission."""
    extra = user_message.extra_data or {}
    if not request.agent_id:
        agent_id = (session.extra_data or {}).get("agent_id")
        if agent_id:
            request = request.model_copy(update={"agent_id": str(agent_id)})
    request, name, execution_message, command = resolve_chat_agent_targets(db, request, user_id)
    for id_field, profile_field, resolved_field in (
        ("agent_id", "agent_profile", "_resolved_agent_profile"),
        ("mention_agent_id", "mention_agent_profile", "_resolved_mention_agent_profile"),
    ):
        agent_id = getattr(request, id_field, None)
        if not agent_id:
            continue
        expected = extra.get(profile_field)
        if not expected:
            expected = _saved_agent_source_profile(
                db,
                chat_id=request.chat_id,
                user_id=user_id,
                agent_id=agent_id,
                user_message_id=user_message.message_id,
                assistant_message_id=assistant_message_id,
            )
        current = getattr(request, resolved_field, None)
        if current and current not in ("local", "builtin") and not expected:
            raise HTTPException(
                status_code=409, detail="无法确认历史云端子智能体的来源，请重新选择该子智能体后发送"
            )
        if expected and current != expected:
            raise HTTPException(
                status_code=403,
                detail="历史子智能体的来源账号已变化，请重新选择；未切换到同名智能体",
            )
    return request, name, execution_message, command
