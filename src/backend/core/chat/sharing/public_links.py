"""Public entry links reuse scoped API credentials; visitor scope never grants account access."""

import re
import secrets
import uuid
from datetime import datetime, timezone

from core.chat.schemas import ChatRequest
from core.foundation.auth import capabilities
from core.foundation.auth.scoped_access.agent_api import (
    prepare_agent_api_request,
    require_agent_manager,
)
from core.foundation.auth.scoped_access.api_keys import ApiKeyService
from core.foundation.auth.scoped_access.public_chat import public_session_matches
from core.foundation.auth.scoped_access.public_identity import digest
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import Artifact, ChatSession, ContentBlock, UserApiKey, UserShadow
from core.foundation.infra.crypto import decrypt_secret, encrypt_secret
from core.workspace.projects.api import prepare_project_api_request, require_project_key_access
from core.workspace.sandbox.permissions.approval import normalize_approval_mode
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError


def require_manager(db, user_id, kind, resource_id):
    if kind not in ("agents", "projects"):
        raise HTTPException(404, detail="Unknown resource")
    if not capabilities.resolve_user_capabilities(db, user_id)["can_use_api_key"]:
        raise HTTPException(403, detail="API access is disabled")
    checker = require_agent_manager if kind == "agents" else require_project_key_access
    return checker(db, user_id, resource_id)


def link_id(user_id, kind, resource_id):
    return "publicchat:resource:" + digest(f"{user_id}:{kind}:{resource_id}")


def get_link(db, user_id, kind, resource_id):
    require_manager(db, user_id, kind, resource_id)
    row = db.get(ContentBlock, link_id(user_id, kind, resource_id))
    if not row:
        return None
    key = db.get(UserApiKey, row.payload["key_id"])
    if not key or key.revoked_at is not None:
        return None
    return {"token": decrypt_secret(row.payload["token_enc"]), "enabled": key.enabled}


def create_link(db, user_id, kind, resource_id):
    require_manager(db, user_id, kind, resource_id)
    # Lock a stable row before checking/creating the singleton link. SQLite's unique
    # ContentBlock PK arbitrates concurrent inserts; Postgres also serializes here.
    db.query(UserShadow).filter(UserShadow.user_id == user_id).with_for_update().first()
    existing = get_link(db, user_id, kind, resource_id)
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    raw = "sk-jx-" + secrets.token_urlsafe(32)
    key = UserApiKey(
        id="ak_" + uuid.uuid4().hex[:20],
        user_id=user_id,
        name="Public chat",
        key_hash=digest(raw),
        key_prefix=raw[:14],
        key_enc=encrypt_secret(raw),
        enabled=True,
        created_at=datetime.now(timezone.utc),
        **({"agent_id": resource_id} if kind == "agents" else {"project_id": resource_id}),
    )
    payload = {"key_id": key.id, "kind": kind, "resource_id": resource_id}
    resource = db.get(ContentBlock, link_id(user_id, kind, resource_id))
    try:
        with db.begin_nested():
            db.add(key)
            if resource:
                resource.payload = {**payload, "token_enc": encrypt_secret(token)}
            else:
                db.add(
                    ContentBlock(
                        id=link_id(user_id, kind, resource_id),
                        payload={**payload, "token_enc": encrypt_secret(token)},
                        updated_by=user_id,
                    )
                )
            db.add(
                ContentBlock(
                    id="publicchat:token:" + digest(token), payload=payload, updated_by=user_id
                )
            )
            db.flush()
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = get_link(db, user_id, kind, resource_id)
        if winner:
            return winner
        raise
    return {"token": token, "enabled": True}


def set_enabled(db, user_id, kind, resource_id, enabled):
    require_manager(db, user_id, kind, resource_id)
    row = db.get(ContentBlock, link_id(user_id, kind, resource_id))
    if not row:
        raise HTTPException(404, detail="Link not found")
    key = ApiKeyService(db).set_enabled(
        user_id,
        row.payload["key_id"],
        enabled,
        **({"agent_id": resource_id} if kind == "agents" else {"project_id": resource_id}),
    )
    if not key:
        raise HTTPException(404, detail="Link not found")
    return get_link(db, user_id, kind, resource_id)


def _scope_name(user):
    return "agent_api_scope" if user.api_key_agent_id else "project_api_scope"


def visitor_sessions(db, user):
    """Candidate sessions of this link visitor (callers order and bound them).

    JSON extraction works on SQLite and Postgres; it only narrows the scan, so
    callers still check each row's complete scope with public_session_matches.
    """
    scope_name = _scope_name(user)
    return db.query(ChatSession).filter(
        ChatSession.user_id == user.user_id,
        ChatSession.deleted_at.is_(None),
        ChatSession.extra_data[scope_name]["api_key_id"].as_string() == user.api_key_id,
        ChatSession.extra_data[scope_name]["public_chat_visitor"].as_string()
        == user.public_chat_visitor,
    )


def claim_browser_conversations(db, user, browser_key):
    """Move one browser's conversations on this link onto the signed-in visitor.

    Links used to recognise visitors by a random key kept in the browser. Whoever
    still holds that key could read those conversations, so presenting it once
    while signed in hands them to the account. Returns how many moved.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", browser_key or ""):
        return 0
    old = digest(browser_key)
    if old == user.public_chat_visitor:
        return 0
    previous = user.model_copy(update={"public_chat_visitor": old})
    scope_name = _scope_name(user)
    rows = visitor_sessions(db, previous).limit(500).with_for_update().populate_existing().all()
    moved = 0
    for row in rows:
        if not public_session_matches(row, previous):
            continue
        scope = {**row.extra_data[scope_name], "public_chat_visitor": user.public_chat_visitor}
        merge_json(
            db, ChatSession.extra_data, ChatSession.chat_id == row.chat_id, {scope_name: scope}
        )
        moved += 1
    preference = db.get(ContentBlock, visitor_preference_id(previous))
    if preference and not db.get(ContentBlock, visitor_preference_id(user)):
        db.add(
            ContentBlock(
                id=visitor_preference_id(user),
                payload=dict(preference.payload),
                updated_by=user.user_id,
            )
        )
    if moved or preference:
        db.commit()
    return moved


def visitor_preference_id(user):
    return "publicchat:preferences:" + digest(f"{user.api_key_id}:{user.public_chat_visitor}")


def visitor_approval_mode(db, user, default=None):
    row = db.get(ContentBlock, visitor_preference_id(user))
    return normalize_approval_mode((row.payload if row else {}).get("tool_approval_mode", default))


def set_visitor_approval_mode(db, user, mode):
    key = visitor_preference_id(user)
    payload = {"tool_approval_mode": normalize_approval_mode(mode)}
    if db.get(ContentBlock, key) is None:
        try:
            with db.begin_nested():
                db.add(ContentBlock(id=key, payload=payload, updated_by=user.user_id))
        except IntegrityError:
            pass  # Another request of this visitor created it first; set the key on that row.
    merge_json(db, ContentBlock.payload, ContentBlock.id == key, payload)
    db.commit()


def prepare_scoped_upload(db, user, chat_id, folder_id=None):
    """Bind a scoped key's upload to its own session, creating it on the first turn."""
    if user.public_chat_visitor and (not chat_id or folder_id):
        raise HTTPException(422, detail="A public upload requires its conversation")
    body = ChatRequest(
        chat_id=chat_id,
        message="Upload",
        agent_id=user.api_key_agent_id,
        project_id=user.api_key_project_id,
    )
    prepare_project_api_request(db, user, body)
    prepare_agent_api_request(db, user, body)
    meta = {"agent_api_key_id": user.api_key_id}
    if user.public_chat_visitor:
        meta.update(
            public_chat_visitor=user.public_chat_visitor, public_chat_key_id=user.api_key_id
        )
    return meta


def validate_visitor_attachments(db, user, attachments):
    for item in attachments:
        artifact = db.get(Artifact, item.file_id)
        session = db.get(ChatSession, artifact.chat_id) if artifact and artifact.chat_id else None
        if (
            not artifact
            or artifact.deleted_at is not None
            or not public_session_matches(session, user)
        ):
            raise HTTPException(403, detail="Attachment is not in this visitor's conversations")
