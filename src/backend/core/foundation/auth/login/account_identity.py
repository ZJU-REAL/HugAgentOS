"""Which platform account a request comes from: desktop host, session cookie or remote Bearer.

``core.foundation.auth.backend`` puts API keys and public chat links in front of this; both need the
account lookup without going through the whole dependency again.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.foundation.auth.accounts.users import UserService
from core.foundation.auth.login import session as sessions
from core.foundation.auth.login.bearer import verify_bearer
from core.foundation.config.settings import settings
from core.foundation.db.repository import AuditLogRepository
from core.foundation.db.threads import run_in_session
from core.foundation.infra.logging import get_logger
from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy.orm import Session

logger = get_logger(__name__)


class UserContext(BaseModel):
    """User context injected into requests after authentication."""

    user_id: str
    user_center_id: str
    username: str
    email: Optional[str] = None
    avatar_url: Optional[str] = None
    api_key_id: Optional[str] = None
    api_key_agent_id: Optional[str] = None
    api_key_project_id: Optional[str] = None
    public_chat_visitor: Optional[str] = None


def auth_mode() -> str:
    return settings.auth.mode


def login_url_data() -> Dict[str, str]:
    """The ``data`` of a 401 the frontend answers by opening the login page."""
    return {"login_url": settings.sso.effective_login_url or settings.sso.login_url}


def unauthorized(code: int, message: str, *, include_login_url: bool = True) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail={
            "code": code,
            "message": message,
            "data": login_url_data() if include_login_url else {},
        },
    )


def _audit_rejected_token(db: Session) -> None:
    try:
        AuditLogRepository(db).create(
            {
                "user_id": None,
                "action": "auth.login.failed",
                "resource_type": "user",
                "resource_id": "unknown",
                "status": "failure",
                "details": {"reason": "invalid_or_expired_token"},
            }
        )
    except Exception as e:
        logger.warning(f"Failed to log auth failure: {e}")


def _bind_bearer_user(db: Session, identity: Dict[str, Any], *, audit_login: bool) -> UserContext:
    user_shadow = UserService(db).get_or_create_user_shadow(
        user_center_id=identity["user_center_id"],
        username=identity["username"],
        email=identity.get("email"),
        avatar_url=identity.get("avatar_url"),
        refresh_unchanged=False,
    )
    if audit_login:
        AuditLogRepository(db).create(
            {
                "user_id": user_shadow.user_id,
                "action": "auth.login.success",
                "resource_type": "user",
                "resource_id": user_shadow.user_id,
                "status": "success",
            }
        )
    return UserContext(
        user_id=user_shadow.user_id,
        user_center_id=user_shadow.user_center_id,
        username=user_shadow.username,
        email=user_shadow.email,
        avatar_url=user_shadow.avatar_url,
    )


async def resolve_bearer_user(token: str, *, audit: bool) -> UserContext:
    identity, checked = await verify_bearer(token)
    if identity is None:
        if audit:
            await run_in_session(_audit_rejected_token)
        raise unauthorized(30002, "Invalid or expired token")
    return await run_in_session(_bind_bearer_user, identity, audit_login=audit and checked)


async def resolve_session_user(request: Request) -> Optional[UserContext]:
    """The signed-in user of the session cookie, None without one; 401 when it has ended."""
    token = request.cookies.get(settings.session.cookie_name)
    if not token:
        return None
    path = request.url.path
    # A page that only watches for changes must not keep its session alive.
    passive = path.endswith("/v1/workbench/catalog/events") or (
        path.endswith("/v1/workbench/catalog") and request.headers.get("if-none-match")
    )
    if passive:
        user_data = await sessions.find_session_by_hash(sessions.hash_token(token))
    else:
        user_data = await sessions.validate_session(token)
    if user_data:
        return UserContext(
            user_id=user_data["user_id"],
            user_center_id=user_data.get("user_center_id", ""),
            username=user_data.get("username", ""),
            email=user_data.get("email"),
            avatar_url=user_data.get("avatar_url"),
        )
    raise unauthorized(30003, "Session expired")


async def resolve_host_user(request: Request) -> Optional[UserContext]:
    from core.foundation.harness.registry.host_identity import host_user_resolver

    resolver = host_user_resolver(request)
    return await run_in_session(lambda db: resolver(request, db)) if resolver is not None else None


async def resolve_account_user(
    request: Request, credentials: Optional[HTTPAuthorizationCredentials]
) -> UserContext:
    """Resolve non-API-key platform account: desktop bridge -> cookie session -> Bearer."""
    if (bridge_user := await resolve_host_user(request)) is not None:
        return bridge_user
    if (session_user := await resolve_session_user(request)) is not None:
        return session_user
    if auth_mode() == "session":
        raise unauthorized(30001, "Authorization required")
    if credentials is None:
        raise unauthorized(30001, "Authorization header required")
    return await resolve_bearer_user(credentials.credentials, audit=True)
