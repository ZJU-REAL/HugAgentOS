"""Durable memory outbox: idempotent admission, one function per kind of job a caller can ask for."""

from __future__ import annotations

import uuid
from typing import Any, Optional

from core.foundation.db.models import MemoryOutbox
from core.foundation.infra.hashing import stable_json_hash
from core.foundation.infra.time import utc_now
from core.memory.context import MemoryContext
from core.memory.outbox import common
from core.memory.profile.store import read_snapshot
from sqlalchemy.exc import IntegrityError


def _admit(
    ctx: MemoryContext, *, job_kind: str, layer: str, identity: dict[str, Any], body: dict[str, Any]
) -> str:
    """Commit one job; the id of the earlier one when ``identity`` was already admitted for the turn."""
    candidate_hash = stable_json_hash(identity)
    message_id = str(
        ctx.message_id
        or f"legacy:{ctx.chat_id or ctx.user_id or 'anonymous'}:{candidate_hash[:24]}"
    )
    scope = {
        "scope_user_id": ctx.effective_scope_user_id,
        "workspace_id": ctx.workspace_id or "default",
    }
    row_id = f"mout_{uuid.uuid4().hex[:24]}"
    with common.SessionLocal() as db:
        db.add(
            MemoryOutbox(
                id=row_id,
                message_id=message_id,
                scope_key=stable_json_hash(scope),
                job_kind=job_kind,
                layer=layer,
                candidate_hash=candidate_hash,
                payload_json={"ctx": common.context_payload(ctx), **body},
                status="pending",
                next_attempt_at=utc_now(),
            )
        )
        try:
            db.commit()
            return row_id
        except IntegrityError:
            db.rollback()
            existing = (
                db.query(MemoryOutbox.id)
                .filter_by(message_id=message_id, layer=layer, candidate_hash=candidate_hash)
                .first()
            )
            if existing is None:
                raise
            return str(existing[0])


def enqueue_pipeline_job(ctx: MemoryContext, user_message: str, assistant_message: str) -> str:
    """A finished turn, to be read for what is worth remembering."""
    body = {"user_message": user_message, "assistant_message": assistant_message}
    return _admit(
        ctx,
        job_kind="pipeline",
        layer="pipeline",
        identity={"ctx": common.context_payload(ctx), **body},
        body=body,
    )


def enqueue_profile_compaction(ctx: MemoryContext) -> str:
    revision = read_snapshot(ctx.user_id, ctx.workspace_id).revision
    return _admit(
        ctx,
        job_kind="profile_compact",
        layer="L1:compact",
        identity={"user_id": ctx.user_id, "workspace_id": ctx.workspace_id, "revision": revision},
        body={"requested_revision": revision},
    )


def enqueue_profile_edit_job(
    ctx: MemoryContext, key: str, text: str, *, operation_id: Optional[str] = None
) -> str:
    """The user's own correction of one profile field."""
    edit = {"operation_id": operation_id or f"edit_{uuid.uuid4().hex}", "key": key, "text": text}
    return _admit(ctx, job_kind="profile_edit", layer="L1:profile_edit", identity=edit, body=edit)


def enqueue_memory_edit_job(
    ctx: MemoryContext, memory_id: str, text: str, *, operation_id: Optional[str] = None
) -> str:
    """The user's own correction of one L2 memory."""
    operation_id = operation_id or f"edit_{uuid.uuid4().hex}"
    edit = {"operation_id": operation_id, "memory_id": memory_id, "text": text}
    return _admit(ctx, job_kind="memory_edit", layer="L2:memory_edit", identity=edit, body=edit)
