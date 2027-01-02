"""Personal, agent and project API credential lifecycle."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import timedelta
from typing import List, Optional, Tuple

from core.foundation.auth import capabilities
from core.foundation.auth.scoped_access import api_key_runs
from core.foundation.auth.scoped_access.agent_api import require_agent_manager
from core.foundation.db.models import LocalUser, UserApiKey, UserShadow
from core.foundation.infra import crypto
from core.foundation.infra.time import as_utc, utc_now
from fastapi import HTTPException
from sqlalchemy.orm import Session

API_KEY_PREFIX = "sk-jx-"
_LAST_USED_THROTTLE_S = 60.0


def _hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ApiKeyService:
    """Service for personal/scoped API-Key CRUD."""

    def __init__(self, db: Session):
        self.db = db

    def _active_query(
        self, user_id: str, agent_id: Optional[str] = None, project_id: Optional[str] = None,
        *, key_id: Optional[str] = None, lock: bool = False,
    ):
        q = self.db.query(UserApiKey).filter(
            UserApiKey.user_id == user_id, UserApiKey.agent_id == agent_id,
            UserApiKey.project_id == project_id, UserApiKey.revoked_at.is_(None),
        )
        if key_id is not None:
            q = q.filter(UserApiKey.id == key_id)
        return q.populate_existing().with_for_update() if lock else q

    def list_keys(
        self, user_id: str, agent_id: Optional[str] = None, *, project_id: Optional[str] = None,
    ) -> List[UserApiKey]:
        return self._active_query(user_id, agent_id, project_id).order_by(UserApiKey.created_at.desc()).all()

    def create_key(
        self, user_id: str, name: str, expires_in_days: Optional[int] = None, *,
        agent_id: Optional[str] = None, project_id: Optional[str] = None,
    ) -> Tuple[UserApiKey, str]:
        if agent_id is not None and project_id is not None:
            raise ValueError("API credentials cannot have two resource scopes")
        if project_id is not None:
            api_key_runs.require_project_access(self.db, user_id, project_id)
        if agent_id is not None:
            require_agent_manager(self.db, user_id, agent_id)

        raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
        now = utc_now()
        row = UserApiKey(
            id=f"ak_{uuid.uuid4().hex[:20]}", user_id=user_id, agent_id=agent_id, project_id=project_id,
            name=(name or "API Key").strip()[:128], key_prefix=raw[:14], key_hash=_hash_key(raw),
            key_enc=crypto.encrypt_secret(raw), enabled=True,
            expires_at=now + timedelta(days=expires_in_days) if expires_in_days and expires_in_days > 0 else None,
            created_at=now,
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row, raw

    def get_key(
        self, user_id: str, key_id: str, agent_id: Optional[str] = None, *, project_id: Optional[str] = None,
    ) -> Optional[UserApiKey]:
        return self._active_query(user_id, agent_id, project_id, key_id=key_id).first()

    def set_enabled(
        self, user_id: str, key_id: str, enabled: bool, agent_id: Optional[str] = None, *, project_id: Optional[str] = None,
    ) -> Optional[UserApiKey]:
        row = self._active_query(user_id, agent_id, project_id, key_id=key_id, lock=True).first()
        if not row:
            return None
        row.enabled = enabled
        if not enabled:
            api_key_runs.cancel_key_runs(self.db, key_id, user_id, utc_now())
        self.db.commit()
        self.db.refresh(row)
        return row

    def revoke_key(
        self, user_id: str, key_id: str, agent_id: Optional[str] = None, *, project_id: Optional[str] = None,
    ) -> bool:
        row = self._active_query(user_id, agent_id, project_id, key_id=key_id, lock=True).first()
        if not row:
            return False
        row.revoked_at, row.enabled = utc_now(), False
        api_key_runs.cancel_key_runs(self.db, key_id, user_id, row.revoked_at)
        self.db.commit()
        return True


def is_api_key_token(token: Optional[str]) -> bool:
    return bool(token) and token.startswith(API_KEY_PREFIX)


def api_key_token_from_header(authorization: Optional[str]) -> Optional[str]:
    parts = (authorization or "").split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token if is_api_key_token(token) else None


def resolve_api_key_identity(db: Session, raw: str) -> Optional[Tuple[UserShadow, UserApiKey]]:
    """Validate an API key and return (owner, key), throttle-updating last_used_at."""
    if not is_api_key_token(raw):
        return None
    # Every request with a key comes here: the key, its owner and the owner's account in one query.
    found = (
        db.query(UserApiKey, UserShadow, LocalUser)
        .join(UserShadow, UserShadow.user_id == UserApiKey.user_id)
        .outerjoin(LocalUser, LocalUser.user_id == UserApiKey.user_id)
        .filter(UserApiKey.key_hash == _hash_key(raw), UserApiKey.revoked_at.is_(None))
        .first()
    )
    if found is None:
        return None
    row, user, account = found
    if not row.enabled or (row.agent_id is not None and row.project_id is not None):
        return None
    if (exp := as_utc(row.expires_at)) is not None and exp < utc_now():
        return None
    if account is not None and account.status != "active":
        return None
    if not capabilities.resolve_user_capabilities(db, str(row.user_id))["can_use_api_key"]:
        return None

    if row.agent_id is not None:
        try:
            require_agent_manager(db, str(row.user_id), str(row.agent_id))
        except HTTPException:
            return None
    if row.project_id is not None:
        try:
            api_key_runs.require_project_access(db, str(row.user_id), str(row.project_id))
        except HTTPException:
            return None

    last = as_utc(row.last_used_at)
    if last is None or (utc_now() - last).total_seconds() > _LAST_USED_THROTTLE_S:
        try:
            row.last_used_at = utc_now()
            db.commit()
        except Exception:
            db.rollback()
    return user, row
