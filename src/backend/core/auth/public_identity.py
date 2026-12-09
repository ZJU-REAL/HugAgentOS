"""Resolve a link visitor without granting the owner's account identity.

A visitor is a person from a user system, never a browser: the platform account
signed in to this site (or the desktop host's account). Their conversations are
stored per link and per person, so they follow the account across devices.
"""
import hashlib
import re
from fastapi import HTTPException
from core.db.models import ContentBlock, UserApiKey
from core.infra.crypto import decrypt_secret
from core.auth.api_keys import resolve_api_key_identity

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def login_required():
    from core.auth.backend import _sso_login_url

    return HTTPException(
        401,
        detail={"code": 30001, "message": "Login required", "data": {"login_url": _sso_login_url()}},
    )


async def resolve_public_identity(request):
    """The person behind a link request, as ``<system>:<id>``; 401 without one.

    Cached on the request state, which the ASGI middleware and the route
    dependency share, so a request validates its session once.
    """
    cached = getattr(request.state, "public_identity", None)
    if cached:
        return cached
    from fastapi.security import HTTPAuthorizationCredentials
    from core.auth.api_keys import is_api_key_token
    from core.auth.backend import resolve_account_user

    # The same account lookup as every other request; an API key never names a visitor.
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    credentials = (
        HTTPAuthorizationCredentials(scheme=scheme, credentials=token.strip())
        if scheme.lower() == "bearer" and token.strip() and not is_api_key_token(token.strip())
        else None
    )
    account = await resolve_account_user(request, credentials)
    if not account.user_id:
        raise login_required()
    identity = "user:" + str(account.user_id)
    request.state.public_identity = identity
    return identity


def resolve_public_user(db, token, visitor):
    from core.auth.backend import UserContext

    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token) or not visitor or len(visitor) > 512:
        raise HTTPException(401, detail="Invalid public chat link")
    row = db.get(ContentBlock, "publicchat:token:" + digest(token))
    key = db.get(UserApiKey, row.payload["key_id"]) if row else None
    identity = (
        resolve_api_key_identity(db, decrypt_secret(key.key_enc)) if key and key.key_enc else None
    )
    if not identity:
        raise HTTPException(401, detail="Public chat link is unavailable")
    owner, key = identity
    return UserContext(
        user_id=owner.user_id,
        user_center_id=owner.user_center_id or "",
        username=owner.username,
        api_key_id=key.id,
        api_key_agent_id=key.agent_id,
        api_key_project_id=key.project_id,
        public_chat_visitor=digest(visitor),
    )
