"""Bounded revocation reconciliation, independent of browser notification reads."""

import logging
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, or_, select, union
from starlette.concurrency import run_in_threadpool

from features.workbench.revocation import stage_unavailable, _close_workers
from features.workbench.constants import BADGE_TTL_S, EXTERNAL_PREFIXES, PLUGIN_LEASE_PREFIX
from core.foundation.infra.ephemeral import get_ephemeral_state
from core.foundation.infra.concurrency.leader import coordination_required
from core.foundation.infra.time import utc_now
from core.foundation.db.engine import SessionLocal
from core.foundation.db.threads import run_in_session
from core.foundation.db.models import ContentBlock
from core.foundation.db.models.plugin_resource import PluginResource

_SWEEP_LOCK = "jx:workbench:revocation-sweep:lock"
_SWEEP_LOCK_SECONDS = 300
_SWEEP_POSITION = "jx:workbench:revocation-sweep:position"
_SWEEP_POSITION_SECONDS = 24 * 60 * 60

def owners(after, limit):
    """Users with something left to revoke; what has expired grants nothing any more."""
    now = utc_now()
    payload = ContentBlock.payload

    def records(prefix, column, *conditions):
        return select(column.label("owner")).where(ContentBlock.id.startswith(prefix, autoescape=True), *conditions)
    candidates = union(
        select(PluginResource.user_id.label("owner")).where(
            PluginResource.status.in_(["active", "starting", "warming", "warm", "closing"])
        ),
        records(
            "workbench_activity:",
            ContentBlock.updated_by,
            or_(
                # Consent has no expiry; instances, badges and notifications end within the hour
                # and are only written together with ``updated_at``.
                *(func.coalesce(payload[name].as_string(), "{}") != "{}" for name in ("grants", "background")),
                ContentBlock.updated_at > now - timedelta(seconds=BADGE_TTL_S),
            ),
        ),
        records(
            "workbench_approval:",
            payload["userId"].as_string(),
            payload["expiresAt"].as_string() > now.isoformat(),
            func.coalesce(payload["revoked"].as_boolean(), False).is_(False),
        ),
        records(
            PLUGIN_LEASE_PREFIX,
            payload["userId"].as_string(),
            payload["expiresAt"].as_float() > now.timestamp(),
            func.coalesce(payload["closed"].as_boolean(), False).is_(False),
        ),
        *(
            records(prefix, payload["subject"].as_string(), payload["expiresAt"].as_integer() > int(now.timestamp()))
            for prefix in EXTERNAL_PREFIXES
        ),
    ).subquery()
    with SessionLocal() as db:
        return list(
            db.scalars(
                select(candidates.c.owner)
                .where(candidates.c.owner.is_not(None), candidates.c.owner > after)
                .order_by(candidates.c.owner)
                .limit(limit)
            )
        )

def stage(user_id):
    # This session is created, used and closed in a single worker thread.
    with SessionLocal() as db:
        return stage_unavailable(db, user_id)

def _owner_rows(db, user_id, resource_ids):
    rows = (
        db.query(PluginResource)
        .filter(
            PluginResource.user_id == user_id,
            PluginResource.resource_id.in_(resource_ids),
        )
        .order_by(PluginResource.resource_id)
        .all()
    )
    for row in rows:
        db.expunge(row)
    return rows

async def reconcile_owner(user_id):
    resource_ids = await run_in_threadpool(stage, user_id)
    return await _close_workers(await run_in_session(_owner_rows, user_id, resource_ids))

async def sweep(after="", limit=100):
    """Reconcile the next batch of users.

    Several workers call this. They take turns and continue at one shared position, so that they
    cover different users instead of all going through the same ones.
    """
    if not coordination_required():
        return await _reconcile_batch(after, limit)
    state, token = get_ephemeral_state(), uuid4().hex
    if not await state.hold(_SWEEP_LOCK, token, ttl=_SWEEP_LOCK_SECONDS):
        return after
    try:
        position = await _reconcile_batch(await state.get(_SWEEP_POSITION) or "", limit)
        await state.put(_SWEEP_POSITION, position, ttl=_SWEEP_POSITION_SECONDS)
        return position
    finally:
        await state.release(_SWEEP_LOCK, token)

async def _reconcile_batch(after, limit):
    batch = await run_in_threadpool(owners, after, limit)
    for user_id in batch:
        try:
            await reconcile_owner(user_id)
        except Exception as error:
            logging.getLogger(__name__).warning("Workbench owner reconciliation deferred: %s", type(error).__name__)
    return batch[-1] if len(batch) == limit else ""
