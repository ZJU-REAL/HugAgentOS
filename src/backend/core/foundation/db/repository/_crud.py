"""Shared SQLAlchemy CRUD helpers for repository classes."""

from __future__ import annotations

from typing import Any, Dict, Optional, Type, TypeVar

from core.foundation.infra.time import utc_now
from sqlalchemy.orm import Session

_T = TypeVar("_T")


def create_record(db: Session, model: Type[_T], data: Dict[str, Any], *, commit: bool = True, refresh: bool = True) -> _T:
    """Insert a new ``model(**data)`` row and commit or flush."""
    record = model(**data)
    db.add(record)
    if commit:
        db.commit()
        if refresh:
            db.refresh(record)
    else:
        db.flush()
    return record


def update_record(db: Session, record: Optional[_T], data: Dict[str, Any], *, commit: bool = True) -> Optional[_T]:
    """Apply ``data`` attributes to ``record``, stamp ``updated_at``, commit or flush."""
    if record is None:
        return None
    for key, value in data.items():
        setattr(record, key, value)
    if hasattr(record, "updated_at"):
        record.updated_at = utc_now()
    if commit:
        db.commit()
        db.refresh(record)
    else:
        db.flush()
    return record
