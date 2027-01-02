"""User-related business logic."""

import uuid
from typing import Any, Dict, Optional, Set

from core.foundation.auth.accounts.user_profile import email_pinned
from core.foundation.auth.capabilities import meta_has_capability
from core.foundation.auth.edition import AccountCapacityExceeded, account_capacity_block_reason
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import UserShadow
from core.foundation.db.repository import AuditLogRepository, UserRepository
from core.foundation.infra.time import utc_now
from sqlalchemy.orm import Session


def _is_builtin(agent_id: str) -> bool:
    from core.capabilities.agents.builtin import get_builtin_subagent

    return get_builtin_subagent(agent_id) is not None


class UserService:
    """Service for user-related operations."""

    def __init__(self, db: Session):
        self.db = db
        self.repo = UserRepository(db)
        self.audit_repo = AuditLogRepository(db)

    def get_or_create_user_shadow(
        self,
        user_center_id: str,
        username: str,
        email: Optional[str] = None,
        avatar_url: Optional[str] = None,
        *,
        refresh_unchanged: bool = True,
    ) -> UserShadow:
        if isinstance(email, str):
            email = email.strip() or None
        if user := self.repo.get_by_user_center_id(user_center_id):
            if email_pinned(user.extra_data):
                email = user.email
            if (
                not refresh_unchanged
                and user.username == username
                and user.email == email
                and (not avatar_url or user.avatar_url == avatar_url)
            ):
                return user
            update_data: Dict[str, Any] = {
                "username": username,
                "email": email,
                "last_sync_at": utc_now(),
            }
            if avatar_url:
                update_data["avatar_url"] = avatar_url
            return self.repo.update(user.user_id, update_data)

        if block_reason := account_capacity_block_reason(self.db):
            raise AccountCapacityExceeded(block_reason)
        user_data = {
            "user_id": f"user_{uuid.uuid4().hex[:16]}",
            "user_center_id": user_center_id,
            "username": username,
            "email": email,
            "avatar_url": avatar_url,
            "last_sync_at": utc_now(),
        }
        user = self.repo.create_or_reuse_by_user_center_id(user_data)
        if user.user_id != user_data["user_id"]:
            return user
        self.audit_repo.create(
            {
                "user_id": user.user_id,
                "action": "user.created",
                "resource_type": "user",
                "resource_id": user.user_id,
                "status": "success",
            }
        )
        return user

    def get_user_settings(self, user_id: str) -> Dict[str, Any]:
        user = self.repo.get_by_id(user_id)
        if not user:
            return {}
        metadata = dict(user.extra_data) if user.extra_data else {}
        from core.memory.settings import MemorySettingsService

        result = MemorySettingsService(self.db).apply_effective_defaults(metadata)
        if result["memory_enabled"] or result["memory_write_enabled"]:
            if not meta_has_capability(self.db, user_id, metadata, "can_use_memory"):
                result["memory_enabled"] = result["memory_write_enabled"] = False
        return result

    def update_user_metadata(self, user_id: str, patch: Dict[str, Any]) -> None:
        """Set these keys of the user's metadata; keys other requests change meanwhile are kept."""
        user = self.repo.get_by_id(user_id)
        if not user:
            return
        user.updated_at = utc_now()
        merge_json(self.db, UserShadow.extra_data, UserShadow.user_id == user_id, patch)
        self.db.commit()
        self.db.refresh(user)

    def _raw_disabled_ids(self, user_id: str, key: str) -> Set[str]:
        user = self.repo.get_by_id(user_id)
        if not user:
            return set()
        raw = dict(user.extra_data or {}).get(key) or []
        return (
            {v.strip() for v in raw if isinstance(v, str) and v.strip()}
            if isinstance(raw, list)
            else set()
        )

    def _set_disabled_id(self, user_id: str, key: str, agent_id: str, enabled: bool) -> None:
        # The new list depends on the stored one: hold the row while computing it.
        user = (
            self.db.query(UserShadow)
            .filter(UserShadow.user_id == user_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if not user:
            raise LookupError(f"User {user_id} not found")
        current = self._raw_disabled_ids(user_id, key)
        current.discard(agent_id) if enabled else current.add(agent_id)
        self.update_user_metadata(user_id, {key: sorted(current)})

    def get_disabled_builtin_subagent_ids(self, user_id: str) -> Set[str]:
        return {
            aid
            for aid in self._raw_disabled_ids(user_id, "disabled_builtin_subagent_ids")
            if _is_builtin(aid)
        }

    def set_builtin_subagent_enabled(self, user_id: str, agent_id: str, enabled: bool) -> None:
        if not _is_builtin(agent_id):
            raise LookupError(f"Builtin sub-agent {agent_id} not found")
        self._set_disabled_id(user_id, "disabled_builtin_subagent_ids", agent_id, enabled)

    def get_disabled_admin_subagent_ids(self, user_id: str) -> Set[str]:
        return self._raw_disabled_ids(user_id, "disabled_admin_subagent_ids")

    def set_admin_subagent_enabled(self, user_id: str, agent_id: str, enabled: bool) -> None:
        self._set_disabled_id(user_id, "disabled_admin_subagent_ids", agent_id, enabled)
