"""Enablement for UI-only packages without altering legacy component semantics."""

import hashlib
from core.foundation.db.models import ContentBlock, UserShadow
from core.foundation.infra.time import utc_now
from sqlalchemy.orm.attributes import flag_modified

def workspace_only(row):
    components = row.component_ids or {}
    ui = row.ui_contributions or {}
    return (
        not components.get("skills")
        and not components.get("mcp")
        and ui.get("version") == 3
        and bool((ui.get("contributes") or {}).get("applications"))
    )

def preference_key(user_id, install_id):
    digest = hashlib.sha256((user_id + "\0" + install_id).encode()).hexdigest()
    return "workbench.plugin_enabled:" + digest

def _switchable(row):
    return workspace_only(row) and (row.import_report or {}).get("workspace_enabled") is not False

def _switched_on(preference):
    """``preference``: the payload of the user's stored choice, None when they made none."""
    return preference is None or preference.get("enabled") is True

def enabled(db, row, user_id):
    if not _switchable(row):
        return False
    preference = db.get(ContentBlock, preference_key(user_id, row.install_id)) if user_id else None
    return _switched_on(preference.payload if preference else None)

def enabled_ids(db, rows, user_id):
    """Install ids among ``rows`` for which :func:`enabled` holds, in one query."""
    keys = {preference_key(user_id, row.install_id): row.install_id for row in rows if _switchable(row)}
    if not keys:
        return set()
    stored = dict(
        db.query(ContentBlock.id, ContentBlock.payload).filter(ContentBlock.id.in_(list(keys))).all()
    )
    return {install_id for key, install_id in keys.items() if _switched_on(stored.get(key))}

def set_enabled(db, row, value, user_id=None):
    if not workspace_only(row):
        return
    if user_id:
        if db.get(UserShadow, user_id) is None:
            raise ValueError("workspace_user_missing")
        # A dedicated row avoids read/modify/write races with unrelated user metadata.
        dialect = db.get_bind().dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        elif dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:
            raise ValueError("unsupported_workspace_database")
        payload = {"enabled": bool(value)}
        statement = insert(ContentBlock).values(
            id=preference_key(user_id, row.install_id), payload=payload, updated_at=utc_now()
        )
        db.execute(
            statement.on_conflict_do_update(
                index_elements=[ContentBlock.id], set_={"payload": payload, "updated_at": utc_now()}
            )
        )
        db.expire_all()
    else:
        row.import_report = {**(row.import_report or {}), "workspace_enabled": bool(value)}
        flag_modified(row, "import_report")
    db.commit()
