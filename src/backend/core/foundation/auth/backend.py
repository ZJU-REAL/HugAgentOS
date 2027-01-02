"""The authentication dependencies of the API: public chat link, API key, then platform account."""

import time
from typing import Optional

from core.foundation.auth.edition import AccountCapacityExceeded
from core.foundation.auth.login import account_identity as accounts
from core.foundation.auth.login.account_identity import UserContext, unauthorized
from core.foundation.auth.scoped_access.api_keys import (
    api_key_token_from_header,
    is_api_key_token,
    resolve_api_key_identity,
)
from core.foundation.auth.scoped_access.public_chat import authenticate_public_request
from core.foundation.auth.scoped_access.scoped_routes import enforce_scoped_route
from core.foundation.db.threads import run_in_session
from core.foundation.infra.logging import get_logger
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

logger = get_logger(__name__)
security = HTTPBearer(auto_error=False)

# How long the ASGI boundary's verdict on an API key stands in for the route's own check. Long
# enough to cover one request's trip through the middleware; a slow upload is checked again.
_API_KEY_REUSE_S = 2.0


def _resolve_api_key_context(token: Optional[str], db: Session) -> Optional[UserContext]:
    identity = resolve_api_key_identity(db, token or "")
    if identity is None:
        return None
    user, key = identity
    return UserContext(
        user_id=user.user_id,
        user_center_id=user.user_center_id or "",
        username=user.username,
        email=user.email,
        avatar_url=user.avatar_url,
        api_key_id=key.id,
        api_key_agent_id=key.agent_id,
        api_key_project_id=key.project_id,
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
        raise unauthorized(30002, "Invalid or expired API key", include_login_url=False)
    if request is not None:
        enforce_scoped_route(request, db, ctx)
        request.state.api_key_verdict = (token, ctx, time.monotonic())
    elif ctx.api_key_agent_id is not None or ctx.api_key_project_id is not None:
        raise HTTPException(status_code=403, detail="Scoped API key requires route context")
    return ctx


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> UserContext:
    """Resolve authenticated user: public chat -> API key -> desktop bridge -> cookie -> Bearer."""
    if request.headers.get("x-public-chat") is not None:
        return await authenticate_public_request(request)

    bearer_token = api_key_token_from_header(request.headers.get("authorization"))
    if bearer_token is None and credentials is not None:
        bearer_token = credentials.credentials.strip()
    if is_api_key_token(bearer_token):
        return await run_in_session(require_api_key_context, bearer_token, request)
    return await accounts.resolve_account_user(request, credentials)


async def _optional_user(request: Request) -> Optional[UserContext]:
    """``get_current_user`` for pages that also serve visitors: no valid account means None."""
    if request.headers.get("x-public-chat") is not None:
        return await authenticate_public_request(request)
    auth_header = request.headers.get("Authorization", "")
    if (raw_bearer := api_key_token_from_header(auth_header)) is not None:
        return await run_in_session(require_api_key_context, raw_bearer, request)
    if (bridge_user := await accounts.resolve_host_user(request)) is not None:
        return bridge_user
    try:
        if (session_user := await accounts.resolve_session_user(request)) is not None:
            return session_user
    except HTTPException:
        return None
    if accounts.auth_mode() == "session" or not auth_header.startswith("Bearer "):
        return None
    try:
        return await accounts.resolve_bearer_user(auth_header.split(" ", 1)[1], audit=False)
    except AccountCapacityExceeded:
        raise
    except Exception as e:
        logger.warning("optional_auth_resolve_failed", error=str(e))
        return None


def require_auth(required: bool = True):
    """Return required or optional FastAPI auth dependency."""
    return get_current_user if required else _optional_user
