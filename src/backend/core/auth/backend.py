"""Authentication and authorization middleware (mock / remote / session / API-key)."""

import time
from typing import Any, Dict, Optional

from core.auth.bearer import verify_bearer
from core.auth.constants import MOCK_TOKEN
from core.auth.edition import AccountCapacityExceeded
from core.auth.users import UserService
from core.config.settings import settings
from core.db.repository import AuditLogRepository
from core.db.threads import run_in_session
from core.infra.logging import get_logger
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy.orm import Session

logger = get_logger(__name__)
security = HTTPBearer(auto_error=False)

# How long the ASGI boundary's verdict on an API key stands in for the route's own check. Long
# enough to cover one request's trip through the middleware; a slow upload is checked again.
_API_KEY_REUSE_S = 2.0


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


def _sso_login_url() -> str:
    return settings.sso.effective_login_url or settings.sso.login_url


def _auth_mode() -> str:
    return settings.auth.mode


def _auth_401(code: int, message: str, *, include_login_url: bool = True) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail={"code": code, "message": message, "data": {"login_url": _sso_login_url()} if include_login_url else {}},
    )


def _audit_rejected_token(db: Session) -> None:
    try:
        AuditLogRepository(db).create({
            "user_id": None, "action": "auth.login.failed", "resource_type": "user",
            "resource_id": "unknown", "status": "failure", "details": {"reason": "invalid_or_expired_token"},
        })
    except Exception as e:
        logger.warning(f"Failed to log auth failure: {e}")


def _bind_bearer_user(db: Session, identity: Dict[str, Any], *, audit_login: bool) -> UserContext:
    user_shadow = UserService(db).get_or_create_user_shadow(
        user_center_id=identity["user_center_id"], username=identity["username"],
        email=identity.get("email"), avatar_url=identity.get("avatar_url"), refresh_unchanged=False,
    )
    if audit_login:
        AuditLogRepository(db).create({
            "user_id": user_shadow.user_id, "action": "auth.login.success",
            "resource_type": "user", "resource_id": user_shadow.user_id, "status": "success",
        })
    return UserContext(
        user_id=user_shadow.user_id, user_center_id=user_shadow.user_center_id,
        username=user_shadow.username, email=user_shadow.email, avatar_url=user_shadow.avatar_url,
    )


async def _resolve_bearer_user(token: str, *, audit: bool) -> UserContext:
    identity, checked = await verify_bearer(token)
    if identity is None:
        if audit:
            await run_in_session(_audit_rejected_token)
        raise _auth_401(30002, "Invalid or expired token")
    return await run_in_session(_bind_bearer_user, identity, audit_login=audit and checked)


def _resolve_api_key_context(token: Optional[str], db: Session) -> Optional[UserContext]:
    from core.auth.api_keys import resolve_api_key_identity

    identity = resolve_api_key_identity(db, token or "")
    if identity is None:
        return None
    user, key = identity
    return UserContext(
        user_id=user.user_id, user_center_id=user.user_center_id or "",
        username=user.username, email=user.email, avatar_url=user.avatar_url,
        api_key_id=key.id, api_key_agent_id=key.agent_id, api_key_project_id=key.project_id,
    )


def require_api_key_context(
    db: Session, token: Optional[str], request: Optional[Request] = None
) -> UserContext:
    """The key's owner, once the key is valid and its scope admits this route; else 401/403.

    The scope middleware and the route dependency both ask. They share the request state, so
    the second one reuses an answer given moments ago for the same key.
    """
    verified = getattr(request.state, "api_key_verdict", None) if request is not None else None
    if verified is not None:
        verified_token, ctx, at = verified
        if verified_token == token and time.monotonic() - at < _API_KEY_REUSE_S:
            return ctx
    ctx = _resolve_api_key_context(token, db)
    if ctx is None:
        raise _auth_401(30002, "Invalid or expired API key", include_login_url=False)
    for attr, mod_path, fn_name in (
        ("api_key_agent_id", "core.auth.agent_api_scope", "enforce_agent_api_route"),
        ("api_key_project_id", "core.auth.project_api_scope", "enforce_project_api_route"),
    ):
        if getattr(ctx, attr) is not None:
            if request is None:
                raise HTTPException(status_code=403, detail="Scoped API key requires route context")
            getattr(__import__(mod_path, fromlist=[fn_name]), fn_name)(request, db, ctx)
    if request is not None:
        request.state.api_key_verdict = (token, ctx, time.monotonic())
    return ctx


async def _resolve_session_user(request: Request) -> Optional[UserContext]:
    token = request.cookies.get(settings.session.cookie_name)
    if not token:
        return None
    try:
        from core.auth.session import validate_session
    except ModuleNotFoundError:
        return None
    passive = request.url.path.endswith("/v1/workbench/catalog/events") or (
        request.url.path.endswith("/v1/workbench/catalog") and request.headers.get("if-none-match")
    )
    if passive:
        from core.auth.session import _hash_token, find_session_by_hash

        user_data = await find_session_by_hash(_hash_token(token))
    else:
        user_data = await validate_session(token)
    if user_data:
        return UserContext(
            user_id=user_data["user_id"], user_center_id=user_data.get("user_center_id", ""),
            username=user_data.get("username", ""), email=user_data.get("email"),
            avatar_url=user_data.get("avatar_url"),
        )
    raise _auth_401(30003, "Session expired")


async def _resolve_host_user(request: Request) -> Optional[UserContext]:
    from core.harness.registry.authentication import host_user_resolver

    resolver = host_user_resolver(request)
    return await run_in_session(lambda db: resolver(request, db)) if resolver is not None else None


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> UserContext:
    """Resolve authenticated user: public chat -> API key -> desktop bridge -> cookie -> Bearer."""
    if request.headers.get("x-public-chat") is not None:
        from core.auth.public_chat import authenticate_public_request

        return await authenticate_public_request(request)

    from core.auth.api_keys import api_key_token_from_header, is_api_key_token

    bearer_token = api_key_token_from_header(request.headers.get("authorization"))
    if bearer_token is None and credentials is not None:
        bearer_token = credentials.credentials.strip()
    if is_api_key_token(bearer_token):
        return await run_in_session(require_api_key_context, bearer_token, request)
    return await resolve_account_user(request, credentials)


async def resolve_account_user(
    request: Request, credentials: Optional[HTTPAuthorizationCredentials]
) -> UserContext:
    """Resolve non-API-key platform account: desktop bridge -> cookie session -> Bearer."""
    auth_mode = _auth_mode()
    if (bridge_user := await _resolve_host_user(request)) is not None:
        return bridge_user
    if (session_user := await _resolve_session_user(request)) is not None:
        return session_user
    if auth_mode == "session":
        raise _auth_401(30001, "Authorization required")
    if credentials is None:
        if auth_mode != "mock":
            raise _auth_401(30001, "Authorization header required")
        token = MOCK_TOKEN
    else:
        token = credentials.credentials
    return await _resolve_bearer_user(token, audit=True)


def require_auth(required: bool = True):
    """Return required or optional FastAPI auth dependency."""
    if required:
        return get_current_user

    async def optional_user(request: Request) -> Optional[UserContext]:
        if request.headers.get("x-public-chat") is not None:
            from core.auth.public_chat import authenticate_public_request

            return await authenticate_public_request(request)
        from core.auth.api_keys import api_key_token_from_header

        auth_mode = _auth_mode()
        auth_header = request.headers.get("Authorization", "")
        if (raw_bearer := api_key_token_from_header(auth_header)) is not None:
            return await run_in_session(require_api_key_context, raw_bearer, request)
        if (bridge_user := await _resolve_host_user(request)) is not None:
            return bridge_user
        try:
            if (session_user := await _resolve_session_user(request)) is not None:
                return session_user
        except HTTPException:
            return None
        if auth_mode == "session":
            return None
        if not auth_header or not auth_header.startswith("Bearer "):
            if auth_mode != "mock":
                return None
            token = MOCK_TOKEN
        else:
            token = auth_header.split(" ", 1)[1]
        try:
            return await _resolve_bearer_user(token, audit=False)
        except AccountCapacityExceeded:
            raise
        except Exception as e:
            logger.warning("optional_auth_resolve_failed", error=str(e))
            return None

    return optional_user
