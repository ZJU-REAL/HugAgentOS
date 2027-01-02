"""Session, identity, model and history preparation for chat execution."""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.chat.compaction.service import load_history, load_session_history
from core.chat.schemas import ChatRequest
from core.chat.service import ChatService
from core.chat.sessions.side_chats import side_chat_history, side_of
from core.chat.sessions.titles import generate_smart_title
from core.foundation.auth.backend import UserContext
from core.foundation.auth.edition import ChatAccessLevel
from core.foundation.auth.model_selection import (
    UserModelSelectionError,
    resolve_user_model_provider_id,
)
from core.foundation.db.models import ChatRun, ChatSession
from core.foundation.db.reserved_chats import reserved_chat_error, reserved_chat_owner, side_chat
from core.foundation.infra.logging import get_logger
from core.models.config import ModelConfigService
from core.models.selection import resolve_effective_chat_model_name
from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = get_logger(__name__)


def clean_id_list(raw: Optional[list]) -> List[str]:
    """Normalize a list of capability IDs: strip whitespace, remove empties."""
    if not isinstance(raw, list):
        return []
    return [str(s).strip() for s in raw if str(s).strip()]


def authenticated_user_id(user: Optional[UserContext]) -> Optional[str]:
    if isinstance(user, UserContext):
        return user.user_id
    return None


def ensure_main_model_configured() -> None:
    """Fail fast with a user-facing error when the main chat model is missing."""
    if ModelConfigService.get_instance().resolve("main_agent") is None:
        raise HTTPException(
            status_code=503,
            detail="当前未配置主对话模型，请先在管理后台配置模型供应商并绑定 main_agent 角色。",
        )


def resolve_selected_model_provider_id(
    db: Session, request: ChatRequest, user_id: str, caps: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    """``caps``: the user's capabilities, when the caller has already read them."""
    can_switch = bool(caps.get("can_switch_model")) if caps is not None else None
    try:
        return resolve_user_model_provider_id(
            db, request.model_provider_id, user_id=user_id, can_switch_model=can_switch
        )
    except UserModelSelectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def resolve_actual_chat_model_name(
    request: ChatRequest,
    selected_model_provider_id: Optional[str],
) -> Optional[str]:
    return resolve_effective_chat_model_name(
        selected_model_provider_id,
        fallback_model_name=request.model_name,
    )


@dataclass(frozen=True)
class ChatBinding:
    """What a chat belongs to and which special page it was opened from."""

    agent_id: Optional[str] = None
    agent_name: Optional[str] = None
    project_id: Optional[str] = None
    plan_chat: bool = False
    workflow_chat: bool = False
    site_chat: bool = False

    def metadata(self) -> Dict[str, Any]:
        flags = ("plan_chat", "workflow_chat", "site_chat")
        found: Dict[str, Any] = {name: True for name in flags if getattr(self, name)}
        if self.agent_id:
            found["agent_id"] = self.agent_id
            if self.agent_name:
                found["agent_name"] = self.agent_name
        return found


def ensure_chat_session(
    chat_service: ChatService,
    chat_id: str,
    user_id: str,
    first_message: str,
    binding: ChatBinding = ChatBinding(),
    *,
    known: Optional[Tuple[ChatSession, ChatAccessLevel]] = None,
):
    """``known``: the chat and the user's access to it, when just read in this transaction."""
    if reserved_chat_owner(chat_id):
        raise HTTPException(status_code=403, detail=reserved_chat_error(chat_id))
    # A side chat exists only through POST /v1/chats/{parent}/side-chats, which
    # records its parent and anchor; a stream must never mint one implicitly.
    if side_chat(chat_id) and side_of(chat_service.session_repo.get_by_id(chat_id)) is None:
        raise HTTPException(status_code=404, detail="侧边对话不存在，请从原对话重新打开")
    # Prefer the edition-aware access resolver before creating a session.
    pair = known or chat_service.get_session_with_access(chat_id, user_id)
    if pair is not None:
        session, level = pair
        if level not in ("admin", "edit"):
            # Read-only access levels are not allowed to write.
            raise HTTPException(status_code=403, detail="只读共享会话不可写入消息")
        if level != "admin":
            # Non-owner member: reuse the session, but never modify the metadata / project_id set by the owner
            return session
        # Owner path: fall through to ensure_session below (includes metadata merge / project attachment)
    # Project attachment (first write only, no cross-project drift) is handled uniformly by ensure_session.
    metadata = binding.metadata()
    session = chat_service.ensure_session(
        chat_id=chat_id,
        user_id=user_id,
        title=generate_smart_title(first_message),
        extra_data={"chat_id": chat_id, **metadata},
        project_id=binding.project_id,
        existing=pair[0] if pair is not None else None,
    )
    if session is None:
        raise HTTPException(status_code=403, detail="会话归属校验失败，无法访问该会话。")
    # Merge missing metadata flags into existing session
    stored = session.extra_data or {}
    has_agent = bool(stored.get("agent_id"))
    missing = {
        name: value
        for name, value in metadata.items()
        if not (has_agent if name.startswith("agent_") else stored.get(name))
    }
    if missing:
        chat_service.update_session(chat_id, user_id, {"extra_data": missing})
    return session


def load_session_messages(
    chat_service: ChatService, chat_id: str, user_id: str
) -> List[Dict[str, Any]]:
    # Checkpoint-aware history loading: when a checkpoint exists, fetch only the tail messages from the DB.
    # Cross-turn tool results are not truncated. See core/chat/compaction/service.py.
    messages = load_session_history(chat_service, chat_id, user_id)
    if messages is None:
        raise HTTPException(status_code=404, detail=f"Session {chat_id} not found")
    # A side chat sees its parent's history up to the anchor as read-only background.
    return side_chat_history(chat_service, chat_id, user_id, messages)


def load_accepted_messages(chat_service: ChatService, run: ChatRun) -> List[Dict[str, Any]]:
    """The history an accepted run starts from, its own question last.

    Acceptance has just checked the access under the chat's lock, and nothing follows the
    question but the run's own empty answer.
    """
    messages = load_history(chat_service, run.chat_id, through_seq=run.user_chat_seq, repair=False)
    return side_chat_history(chat_service, run.chat_id, run.user_id, messages)
