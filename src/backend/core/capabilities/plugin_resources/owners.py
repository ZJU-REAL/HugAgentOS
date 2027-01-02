"""Resource owner validation and provider session identity."""

import hashlib
import json

from core.capabilities.plugin_resources import installation
from core.foundation.config.local_mode import local_mode_enabled
from core.foundation.db.models import ChatSession
from core.foundation.harness.registry.resource_owners import resource_owner
from fastapi import HTTPException


def execution_scope():
    return "local" if local_mode_enabled() else "cloud"


def runtime_session(row):
    if row.chat_id is not None:
        return row.chat_id
    # Provider session IDs are execution containers, never conversation records.
    binding = [
        row.user_id,
        row.application_key,
        row.install_id,
        row.revision,
        row.scope,
        row.instance_id,
    ]
    return "workbench-" + hashlib.sha256(json.dumps(binding).encode()).hexdigest()


def application_binding(db, user_id, key, install_id, revision, scope, module_id, selected=None):
    return resource_owner().binding(
        db, user_id, key, install_id, revision, scope, module_id, selected
    )


def resolve_installation(db, row, user_id):
    if row.application_key is not None:
        return resource_owner().resolve_installation(db, row, user_id)

    selected = installation.resolve(db, row.slug, user_id, row.install_id)
    if selected.revision != row.revision:
        raise HTTPException(409, "plugin_revision_changed")
    return selected


def owns_chat(db, chat_id, user_id):
    chat = db.get(ChatSession, chat_id)
    return chat is not None and chat.user_id == user_id and chat.deleted_at is None


def validate(db, row, user_id, selected=None):
    if row.chat_id is not None:
        if row.application_key is not None or row.instance_id is not None:
            raise HTTPException(403, "resource_owner_invalid")
        if not owns_chat(db, row.chat_id, user_id):
            raise HTTPException(403, "conversation_unavailable")
    else:
        if not row.application_key or not row.instance_id:
            raise HTTPException(403, "resource_owner_invalid")
        application_binding(
            db,
            user_id,
            row.application_key,
            row.install_id,
            row.revision,
            row.scope,
            row.module_id,
            selected,
        )
