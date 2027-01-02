"""Generic 1:1 per-user CLI connection repository and session-update helper."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Generic, Optional, Type, TypeVar

from core.foundation.infra.time import utc_now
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

    def update(
        self, user_id: str, data: Dict[str, Any], *, when: Optional[Callable[[T], bool]] = None
    ) -> Optional[T]:
        """Write ``data``. With ``when``, only if the stored row still satisfies it: a background
        login reports minutes later, and by then the row may belong to a newer login."""
        if when is None:
            record = self.get(user_id)
        else:
            record = (
                self.db.query(self.model).filter(self.model.user_id == user_id)
                .populate_existing().with_for_update().first()
            )
        if not record or (when is not None and not when(record)):
            self.db.rollback()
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
    when: Optional[Callable[[Any], bool]] = None,
) -> bool:
    """Update a connection record in an independent DB session (for background tasks).

    False when nothing was written: ``when`` did not hold, or the update failed (logged)."""
    from core.foundation.db.engine import SessionLocal

    try:
        with SessionLocal() as db:
            return repo_cls(db).update(user_id, data, when=when) is not None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s] update_connection user=%s failed: %s", log_tag, user_id, exc)
        return False
