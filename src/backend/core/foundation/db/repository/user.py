"""Data access layer — user repositories."""

from typing import Any, Dict, Optional

from core.foundation.db.models import LocalUser, UserShadow
from core.foundation.db.repository._crud import create_record, update_record
from core.foundation.infra.time import utc_now
from sqlalchemy import case
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


class UserRepository:
    """Repository for user operations."""

    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, user_id: str) -> Optional[UserShadow]:
        return self.db.query(UserShadow).filter(UserShadow.user_id == user_id).first()

    def get_by_user_center_id(self, user_center_id: str) -> Optional[UserShadow]:
        return (
            self.db.query(UserShadow)
            .filter(UserShadow.user_center_id == user_center_id)
            .order_by(UserShadow.created_at.asc(), UserShadow.user_id.asc())
            .first()
        )

    def create(self, user_data: Dict[str, Any]) -> UserShadow:
        return create_record(self.db, UserShadow, user_data)

    def create_or_reuse_by_user_center_id(self, user_data: Dict[str, Any]) -> UserShadow:
        try:
            return self.create(user_data)
        except IntegrityError:
            self.db.rollback()
            existing = self.get_by_user_center_id(user_data["user_center_id"])
            if existing is None:
                raise
            return existing

    def update(self, user_id: str, update_data: Dict[str, Any]) -> Optional[UserShadow]:
        return update_record(self.db, self.get_by_id(user_id), update_data)


class LocalUserRepository:
    """Local account Repository."""

    def __init__(self, db: Session):
        self.db = db

    def get(self, user_id: str) -> Optional[LocalUser]:
        return self.db.query(LocalUser).filter(LocalUser.user_id == user_id).first()

    def _get_joined(self, condition) -> Optional[tuple[LocalUser, UserShadow]]:
        # An SSO account may share a local account's name; only the local one signs in with it
        # (it is its own user center, see uq_users_shadow_local_username).
        row = (
            self.db.query(LocalUser, UserShadow).join(UserShadow, LocalUser.user_id == UserShadow.user_id)
            .filter(condition)
            .order_by(case((UserShadow.user_center_id == UserShadow.user_id, 0), else_=1), UserShadow.created_at)
            .first()
        )
        return tuple(row) if row is not None else None

    def get_by_username(self, username: str) -> Optional[tuple[LocalUser, UserShadow]]:
        return self._get_joined(UserShadow.username == username)

    def get_by_email(self, email: str) -> Optional[tuple[LocalUser, UserShadow]]:
        return self._get_joined(UserShadow.email == email) if email else None

    def create(self, data: Dict[str, Any]) -> LocalUser:
        return create_record(self.db, LocalUser, data, commit=False)

    def update(self, user_id: str, data: Dict[str, Any]) -> Optional[LocalUser]:
        return update_record(self.db, self.get(user_id), data)

    def set_status(self, user_id: str, status: str) -> bool:
        record = self.get(user_id)
        if not record:
            return False
        record.status, record.updated_at = status, utc_now()
        self.db.commit()
        return True
