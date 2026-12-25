"""Shared authentication dependencies."""

import hmac
import os
from typing import Optional

from core.auth.backend import UserContext, require_auth
from core.config.settings import settings
from core.db.repository import AuditLogRepository
from core.db.threads import run_in_session
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session


def _static_token(env_var: str, settings_attr: str) -> str:
    """The configured console token: the environment variable wins over settings."""
    return os.getenv(env_var) or getattr(settings.auth, settings_attr, "")


def _bearer_matches(authorization: Optional[str], token: str) -> bool:
    """Whether ``authorization`` is exactly ``Bearer <token>`` (constant-time compare)."""
    if not token or not authorization:
        return False
    return hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode())


def _require_token_or_flag(
    env_var: str, settings_attr: str, label: str, action_base: str, meta_flag: str
):
    """Factory for the console auth dependency (``require_config``).

    Either path grants access:
    1. Static token: ``Authorization: Bearer <CONFIG_TOKEN>`` matches;
    2. Session user: the current logged-in user's ``metadata`` carries ``meta_flag``
       (or ``role==super_admin``), so an admin can grant console access per user on the
       user-management page without handing out a token.

    When neither holds, write an audit denial only if a header was sent (avoids amplifying probe
    traffic), then raise 401. ``action_base`` (e.g. ``"config"``) derives the paired audit actions
    ``{base}.access_granted`` / ``{base}.access_denied``.

    Like every dependency here, it resolves the session (Redis) on the event
    loop and does all of its database work in one ``run_in_session`` call.
    """
    granted_action = f"{action_base}.access_granted"
    denied_action = f"{action_base}.access_denied"

    def authorize(
        db: Session, request: Request, authorization: Optional[str], user_id: Optional[str]
    ) -> None:
        token = _static_token(env_var, settings_attr)
        if _bearer_matches(authorization, token):
            _audit_grant(db, request, granted_action, user_id=None, via="token")
            return
        if user_id and _user_has_meta_flag(db, user_id, meta_flag):
            _audit_grant(db, request, granted_action, user_id=user_id, via="session")
            return
        # Host identity (desktop bridge): the shell-injected cloud identity is
        # accepted when it carries the same flag. Deployments without a host
        # resolver, or requests it does not claim, skip this without any I/O.
        from core.harness.registry.authentication import host_user_resolver

        resolver = host_user_resolver(request)
        host_user = resolver(request, db) if resolver is not None else None
        if host_user is not None and _user_has_meta_flag(db, host_user.user_id, meta_flag):
            _audit_grant(
                db, request, granted_action, user_id=host_user.user_id, via="desktop_bridge"
            )
            return
        if not token and not user_id:
            raise HTTPException(
                status_code=503,
                detail=f"{label} access not configured ({env_var} not set)",
            )
        if authorization:
            AuditLogRepository(db).log_denial(
                user_id=user_id,
                action=denied_action,
                reason="invalid_token",
                required=f"{label}_token",
                actual="mismatch",
                resource_type="token",
                request=request,
            )
        raise HTTPException(status_code=401, detail="Unauthorized")

    async def dependency(
        request: Request,
        authorization: Optional[str] = Header(None),
    ) -> None:
        user_id = None
        if not _bearer_matches(authorization, _static_token(env_var, settings_attr)):
            user_id = await _resolve_session_user_id(request)
        await run_in_session(authorize, request, authorization, user_id)

    return dependency


_AUDIT_GRANT_METHODS = ("POST", "PUT", "PATCH", "DELETE")


def _audit_grant(
    db: Session, request: Request, granted_action: str, *, user_id: Optional[str], via: str
) -> None:
    """Audit **successful use** of a console privilege ("who did what").

    Only write operations are recorded: GET polling is high-volume and low-risk, and would flood
    audit_logs. Best-effort; never blocks the request.
    """
    try:
        if request.method.upper() not in _AUDIT_GRANT_METHODS:
            return
        from core.infra.logging import trace_id_var

        AuditLogRepository(db).create(
            {
                "trace_id": trace_id_var.get() or None,
                "user_id": user_id,
                "action": granted_action,
                "resource_type": "backend_console",
                "details": {
                    "method": request.method.upper(),
                    "path": request.url.path,
                    "via": via,
                },
                "ip_address": request.client.host if request.client else None,
                "user_agent": request.headers.get("user-agent"),
                "status": "success",
            }
        )
    except Exception:  # noqa: BLE001 — an audit failure must never block a console request
        pass


require_config = _require_token_or_flag(
    "CONFIG_TOKEN", "config_token", "Config", "config", "can_system_config"
)


async def _resolve_session_user_id(request: Request) -> Optional[str]:
    """The user_id behind the session cookie (same source as ``/v1/auth/session/check``)."""
    try:
        from core.auth.session import validate_session

        token = request.cookies.get(settings.session.cookie_name)
        if token:
            payload = await validate_session(token)
            if payload:
                return payload.get("user_id")
    except Exception:  # noqa: BLE001 — auth failure degrades safely to anonymous
        pass
    return None


async def console_actor(request: Request) -> str:
    """Who is acting on a console endpoint: the session user, else the static token.

    A dependency, so the console routes that record it can stay plain ``def``
    routes and do their database work in FastAPI's worker threads.
    """
    return await _resolve_session_user_id(request) or "config_token"


def _user_has_meta_flag(db: Session, user_id: str, flag: str) -> bool:
    """Whether the user holds a page-level console flag (super_admin implies everything)."""
    from core.auth.capabilities import user_has_capability

    return user_has_capability(db, user_id, flag)


def user_can_manage_system_settings(db: Session, user_id: Optional[str]) -> bool:
    """Whether the user may manage model access, service config and other delegated settings.

    1. Capability flag ``can_system_config`` (implied by ``super_admin``): the admin created by
       ``hugagent onboard`` in local mode, and EE-authorized users;
    2. CE + ``AUTH_MODE=mock``: any authenticated user. Every mock request resolves to the same
       default user, so there is no identity boundary and a stricter gate would only lock the
       sole user out.
    """
    if not user_id:
        return False
    if _user_has_meta_flag(db, user_id, "can_system_config"):
        return True
    return settings.edition.edition == "ce" and settings.auth.mode == "mock"


def _authorize_delegated(
    db: Session,
    request: Request,
    user: Optional[UserContext],
    *,
    token: str,
    token_grant: str,
    allowed,
    action: str,
    required: str,
    forbidden: str,
) -> str:
    """Shared body of the delegated console gates (runs in a worker thread).

    A matching static token wins; otherwise the resolved user must pass
    ``allowed(db, user_id)``. Grants are audited for writes, denials whenever a
    credential or user was presented.
    """
    authorization = request.headers.get("authorization")
    if _bearer_matches(authorization, token):
        _audit_grant(db, request, f"{action}.access_granted", user_id=None, via="token")
        return token_grant
    if user is not None and allowed(db, user.user_id):
        _audit_grant(db, request, f"{action}.access_granted", user_id=user.user_id, via="session")
        return user.user_id
    if authorization or user is not None:
        AuditLogRepository(db).log_denial(
            user_id=user.user_id if user else None,
            action=f"{action}.access_denied",
            reason="insufficient_permission",
            required=required,
            actual="regular_user" if user else "anonymous",
            resource_type="backend_console",
            request=request,
        )
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    raise HTTPException(status_code=403, detail=forbidden)


async def require_system_settings(
    request: Request,
    user: Optional[UserContext] = Depends(require_auth(False)),
) -> str:
    """System-settings gate, the CE delegated version of ``require_config``.

    Accepts the static CONFIG_TOKEN (scripts / ops) or a user passing
    ``user_can_manage_system_settings``. Unlike ``require_config`` it resolves the user via the
    full ``get_current_user`` chain: the CE tree has no ``core/auth/session.py``, so the
    cookie-validation path always fails there.
    """
    return await run_in_session(
        _authorize_delegated,
        request,
        user,
        token=_static_token("CONFIG_TOKEN", "config_token"),
        token_grant="config_token",
        allowed=user_can_manage_system_settings,
        action="system_settings",
        required="can_system_config",
        forbidden="需要系统配置权限",
    )
