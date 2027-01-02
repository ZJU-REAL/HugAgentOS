"""Revisioned ProfileMemory store.

This module is the only place that performs profile read-modify-write.  Every
commit compares the revision it read, so a stale updater cannot overwrite a
field committed by another worker while an LLM compaction was in flight.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, TypeVar

from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import ProfileMemory
from sqlalchemy.exc import IntegrityError

T = TypeVar("T")

_MAX_RECEIPTS = 200


@dataclass(frozen=True)
class ProfileSnapshot:
    user_id: str
    workspace_id: str
    content_md: str
    revision: int
    effect_receipts: dict = field(default_factory=dict)
    exists: bool = True


class ProfileConflictError(RuntimeError):
    pass


def read_snapshot(user_id: str, workspace_id: str = "default") -> ProfileSnapshot:
    with SessionLocal() as db:
        row = db.query(ProfileMemory).filter_by(user_id=user_id, workspace_id=workspace_id).first()
        if row is None:
            return ProfileSnapshot(
                user_id=user_id,
                workspace_id=workspace_id,
                content_md="",
                revision=-1,
                effect_receipts={},
                exists=False,
            )
        return ProfileSnapshot(
            user_id=user_id,
            workspace_id=workspace_id,
            content_md=row.content_md or "",
            revision=int(row.revision or 0),
            effect_receipts=dict(row.effect_receipts or {}),
        )


def commit_snapshot(
    snapshot: ProfileSnapshot,
    content_md: str,
    *,
    compacted: bool = False,
    effect_receipts: dict | None = None,
) -> bool:
    """Commit only if the durable revision still matches ``snapshot``."""

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        if not snapshot.exists:
            row = ProfileMemory(
                user_id=snapshot.user_id,
                workspace_id=snapshot.workspace_id,
                content_md=content_md,
                revision=0,
                effect_receipts=dict(effect_receipts or snapshot.effect_receipts or {}),
                updated_at=now,
                last_compacted_at=now if compacted else None,
            )
            db.add(row)
            try:
                db.commit()
                return True
            except IntegrityError:
                db.rollback()
                return False

        fields = {
            "content_md": content_md,
            "revision": snapshot.revision + 1,
            "effect_receipts": dict(effect_receipts or snapshot.effect_receipts or {}),
            "updated_at": now,
        }
        if compacted:
            fields["last_compacted_at"] = now
        affected = (
            db.query(ProfileMemory)
            .filter(
                ProfileMemory.user_id == snapshot.user_id,
                ProfileMemory.workspace_id == snapshot.workspace_id,
                ProfileMemory.revision == snapshot.revision,
            )
            .update(fields, synchronize_session=False)
        )
        db.commit()
        return bool(affected)


def with_receipt(snapshot: ProfileSnapshot, effect_id: str | None, value: object) -> dict:
    """The snapshot's receipts plus this effect's, the newest ``_MAX_RECEIPTS`` of them."""
    receipts = dict(snapshot.effect_receipts)
    if effect_id:
        receipts[effect_id] = value
    return dict(list(receipts.items())[-_MAX_RECEIPTS:])


def mutate_profile(
    user_id: str,
    workspace_id: str,
    transform: Callable[[str], tuple[str, T]],
    *,
    max_retries: int = 8,
    effect_id: str | None = None,
) -> tuple[T, str]:
    """Apply ``transform`` to the freshest profile and CAS its result.

    ``transform`` may be called again after a conflict, so it must be pure with
    respect to its input.  Returns its second value and the profile's text now.
    """

    for _attempt in range(max_retries):
        snapshot = read_snapshot(user_id, workspace_id)
        if effect_id and effect_id in snapshot.effect_receipts:
            return snapshot.effect_receipts[effect_id], snapshot.content_md
        content_md, value = transform(snapshot.content_md)
        receipts = with_receipt(snapshot, effect_id, value)
        if content_md == snapshot.content_md and receipts == snapshot.effect_receipts:
            return value, content_md
        if commit_snapshot(snapshot, content_md, effect_receipts=receipts):
            return value, content_md
    raise ProfileConflictError(f"profile CAS retries exhausted for {user_id}/{workspace_id}")


def delete_profile(user_id: str, workspace_id: str) -> bool:
    with SessionLocal() as db:
        affected = (
            db.query(ProfileMemory)
            .filter_by(user_id=user_id, workspace_id=workspace_id)
            .delete(synchronize_session=False)
        )
        db.commit()
        return bool(affected)
