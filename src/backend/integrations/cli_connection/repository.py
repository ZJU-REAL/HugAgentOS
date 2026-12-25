"""Generic 1:1 per-user CLI connection repository and session-update helper."""

from __future__ import annotations

import logging
from typing import Any, Dict, Generic, Optional, Type, TypeVar

from core.infra.time import utc_now
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

T = TypeVar("T")


class UserConnectionRepository(Generic[T]):
    """Generic CRUD for 1:1 per-user connection tables (keyed by ``user_id``)."""

    model: Type[T]

    def __init__(self, db: Session):
        self.db = db

    def get(self, user_id: str) -> Optional[T]:
        return self.db.query(self.model).filter(self.model.user_id == user_id).first()

    def ensure(self, user_id: str) -> T:
        """Idempotent: return existing record, otherwise create a disconnected record."""
        record = self.get(user_id)
        if record:
            return record
        record = self.model(user_id=user_id, status="disconnected")
        self.db.add(record)
        try:
            self.db.commit()
        except IntegrityError:
            # Another first request of the same user created it in between.
            self.db.rollback()
            record = self.get(user_id)
            if record is None:
                raise
            return record
        self.db.refresh(record)
        return record

    def update(self, user_id: str, data: Dict[str, Any]) -> Optional[T]:
        record = self.get(user_id)
        if not record:
            return None
        for k, v in data.items():
            setattr(record, k, v)
        record.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(record)
        return record


def update_connection_in_session(
    repo_cls: Type[UserConnectionRepository[Any]],
    user_id: str,
    data: Dict[str, Any],
    *,
    log_tag: str,
) -> None:
    """Update a connection record in an independent DB session (for background tasks)."""
    from core.db.engine import SessionLocal

    try:
        with SessionLocal() as db:
            repo_cls(db).update(user_id, data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] update_connection user=%s failed: %s", log_tag, user_id, exc)
