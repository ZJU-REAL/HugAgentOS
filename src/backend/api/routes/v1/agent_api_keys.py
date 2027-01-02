"""Owner-managed credentials and call metadata for one published sub-agent."""

from typing import Literal, Optional

from api.routes.v1._scoped_api_keys import (
    ScopedApiKeyCreateRequest as CreateAgentApiKeyRequest,
    ScopedApiKeyToggleRequest as ToggleAgentApiKeyRequest,
    create_scoped_key,
    list_scoped_keys,
    require_api_key_capability,
    reveal_scoped_key,
    revoke_scoped_key,
    toggle_scoped_key,
)
from core.foundation.auth.scoped_access.agent_api import list_agent_api_calls, require_agent_manager
from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.capabilities import resolve_user_capabilities
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import paginated_response
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

router = APIRouter(prefix="/v1/agents", tags=["Agent API Keys"])


def _manager(
    agent_id: str,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_api_key_capability(db, user.user_id, resolve_capabilities=resolve_user_capabilities)
    require_agent_manager(db, user.user_id, agent_id)
    return user


@router.get("/{agent_id}/api-keys", summary="当前账号的子智能体 API Key")
def list_keys(agent_id: str, user: UserContext = Depends(_manager), db: Session = Depends(get_db)):
    return list_scoped_keys(db, user.user_id, scope_field="agent_id", agent_id=agent_id)


@router.post("/{agent_id}/api-keys", status_code=201, summary="申请子智能体专属 API Key")
def create_key(
    agent_id: str,
    body: CreateAgentApiKeyRequest,
    response: Response,
    user: UserContext = Depends(_manager),
    db: Session = Depends(get_db),
):
    return create_scoped_key(db, user.user_id, body, response, scope_field="agent_id", agent_id=agent_id)


@router.get("/{agent_id}/api-keys/{key_id}/reveal", summary="复制子智能体 API Key")
def reveal_key(
    agent_id: str,
    key_id: str,
    response: Response,
    user: UserContext = Depends(_manager),
    db: Session = Depends(get_db),
):
    return reveal_scoped_key(db, user.user_id, key_id, response, scope_field="agent_id", agent_id=agent_id)


@router.patch("/{agent_id}/api-keys/{key_id}", summary="启停子智能体 API Key")
async def toggle_key(
    agent_id: str,
    key_id: str,
    body: ToggleAgentApiKeyRequest,
    user: UserContext = Depends(_manager),
):
    return await toggle_scoped_key(user.user_id, key_id, body.enabled, scope_field="agent_id", agent_id=agent_id)


@router.delete("/{agent_id}/api-keys/{key_id}", summary="撤销子智能体 API Key")
async def revoke_key(agent_id: str, key_id: str, user: UserContext = Depends(_manager)):
    return await revoke_scoped_key(user.user_id, key_id, agent_id=agent_id)


@router.get("/{agent_id}/api-calls", summary="当前账号的子智能体 API 调用记录")
def list_calls(
    agent_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    key_id: Optional[str] = Query(None, max_length=64),
    status: Optional[
        Literal["running", "completed", "failed", "cancelled", "needs_attention"]
    ] = None,
    user: UserContext = Depends(_manager),
    db: Session = Depends(get_db),
):
    items, total = list_agent_api_calls(
        db, user.user_id, agent_id, page=page, page_size=page_size, key_id=key_id, status=status
    )
    return paginated_response(items, page, page_size, total)
