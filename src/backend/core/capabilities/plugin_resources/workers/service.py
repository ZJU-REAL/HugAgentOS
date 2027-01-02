"""Use, close and reconcile installed plugins' workers. Runtime behavior remains package-owned."""

import asyncio
import json
import logging
import time
import uuid

import httpx
from core.capabilities.plugin_resources import owners, store
from core.capabilities.plugin_resources.crypto import encrypt_secret
from core.capabilities.plugin_resources.transport import RuntimeTransport
from core.foundation.db.threads import run_in_session
from core.foundation.harness.registry.resource_owners import resource_owner
from core.foundation.infra.failures import record_best_effort_failure
from core.workspace.sandbox import factory as sandbox_factory
from core.workspace.sandbox.processes.completion import interrupt_process
from fastapi import HTTPException

logger = logging.getLogger(__name__)


def authorized(db, resource_id, user_id):
    row = store.get(db, resource_id, user_id)
    if row.status != "active" or row.expires_at < time.time():
        raise HTTPException(410, "resource_expired")
    validate_binding(db, row, user_id)
    return row


def validate_binding(db, row, user_id):
    if row.application_key is not None:
        resource_owner().authorize(db, row)
    selected = owners.resolve_installation(db, row, user_id)
    owners.validate(db, row, user_id, selected)
    return row


def detached(db, row):
    """``row`` with its columns loaded, detached so it can be read after the session closes."""
    db.refresh(row)
    db.expunge(row)
    return row


def authorized_row(db, resource_id, user_id):
    """``authorized`` for async callers: the row comes back detached."""
    return detached(db, authorized(db, resource_id, user_id))


async def request(row, path, body=None, *, transport=None):
    if transport is not None:
        return await transport.request(path, body)
    async with RuntimeTransport(store.descriptor(row)) as connection:
        return await connection.request(path, body)


async def command(row, payload, *, actor, connection_id="", transport=None):
    body = {**payload, "actor": actor, "connection_id": connection_id}
    if body.get("action") in {"storage_state", "checkpoint"}:
        raise HTTPException(403, "checkpoint_requires_explicit_save")
    return await request(row, "/command", body, transport=transport)


def _save_checkpoint(db, user_id, install_id, name, state):
    record = store.PluginResourceCheckpoint(
        checkpoint_id=uuid.uuid4().hex,
        user_id=user_id,
        install_id=install_id,
        name=name[:80],
        state_enc=encrypt_secret(json.dumps(state)),
    )
    db.add(record)
    db.commit()
    return {"checkpoint_id": record.checkpoint_id, "name": record.name}


async def checkpoint(row, name, connection_id, *, transport=None):
    if row.application_key is not None:
        raise HTTPException(403, "application_checkpoint_not_granted")
    state = await request(
        row,
        "/command",
        {
            "id": uuid.uuid4().hex,
            "actor": "user",
            "connection_id": connection_id,
            "action": "checkpoint",
            "params": {},
        },
        transport=transport,
    )
    return await run_in_session(_save_checkpoint, row.user_id, row.install_id, name, state["state"])


def _mark_closed(db, resource_id):
    db.query(store.PluginResource).filter_by(resource_id=resource_id).update(
        {"status": "closed"}, synchronize_session=False
    )
    db.query(store.PluginResourceTicket).filter_by(resource_id=resource_id).delete()
    db.query(store.PluginResourceAssetTicket).filter_by(resource_id=resource_id).delete()
    db.commit()


async def close(row):
    """Stop a resource worker, then retire its row and tickets.

    ``row`` only supplies the worker's coordinates; the database work runs on a
    session of its own after the network calls, so callers never hold a
    connection across the shutdown.
    """
    if row.application_key is not None:
        return await resource_owner().close(row)
    try:
        target = store.descriptor(row)
    except HTTPException:
        target = {}
    if target.get("url") and target.get("headers"):
        try:
            await request(row, "/shutdown", {})
        except HTTPException:
            provider = sandbox_factory.get_sandbox_provider()
            if target.get("provider") == provider.name and target.get("process_id"):
                try:
                    await interrupt_process(
                        provider,
                        target["process_id"],
                        session_id=owners.runtime_session(row),
                        user_id=row.user_id,
                    )
                except Exception as fallback_error:
                    record_best_effort_failure(
                        "core.capabilities.plugin_resources.workers.service:close", fallback_error
                    )
    await run_in_session(_mark_closed, row.resource_id)


def _candidates(db, user_id, after, limit):
    query = db.query(store.PluginResource).filter(
        store.PluginResource.status.in_(["active", "starting", "warming", "warm", "closing"])
    )
    if user_id:
        query = query.filter_by(user_id=user_id)
    rows = (
        query.filter(store.PluginResource.resource_id > after)
        .order_by(store.PluginResource.resource_id)
        .limit(limit)
        .all()
    )
    for row in rows:
        db.expunge(row)
    return rows


def _validate_binding(db, resource_id, user_id):
    validate_binding(db, db.get(store.PluginResource, resource_id), user_id)


async def reconcile(user_id=None, after="", limit=100):
    """Close persisted workers that are expired, unbound or no longer answering.

    Rows are read, and each binding is checked, on short sessions of their own;
    the liveness probes and shutdowns in between hold no connection.
    """
    rows = await run_in_session(_candidates, user_id, after, limit)

    async def valid(row):
        if row.status == "closing" or row.expires_at <= time.time():
            return False
        if row.status in {"starting", "warming"}:
            return True
        try:
            await run_in_session(_validate_binding, row.resource_id, row.user_id)
            target = store.descriptor(row)
            async with httpx.AsyncClient(
                timeout=3, trust_env=False, headers=target["headers"]
            ) as client:
                response = await client.get(target["url"] + "/state")
                return response.status_code == 200 and not response.json().get("closed")
        except Exception:
            return False

    results = await asyncio.gather(*(valid(row) for row in rows))
    for row, alive in zip(rows, results):
        if not alive:
            try:
                await close(row)
            except Exception as exc:
                logger.warning(
                    "Resource cleanup failed for %s: %s", row.resource_id, type(exc).__name__
                )
    return rows[-1].resource_id if len(rows) == limit else ""
