"""Background opt-in resource startup, bound to a conversation sandbox lifetime."""

from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
from core.capabilities.plugin_resources import installation, owners, store
from core.capabilities.plugin_resources.workers import admission
from core.capabilities.plugin_resources.workers.reservation import WorkerRequest
from core.capabilities.plugins.progressive_loading.models import visible_installations
from core.foundation.db.threads import run_in_session
from core.foundation.harness.registry import device_catalog
from core.foundation.harness.registry.evaluation import is_evaluation_session
from core.workspace.sandbox.sessions.registry import bind
from fastapi import HTTPException

logger = logging.getLogger(__name__)


@dataclass
class _PrewarmState:
    guard: object = field(default_factory=threading.Lock)
    jobs: dict = field(default_factory=dict)
    closing: dict = field(default_factory=dict)
    shutdown: bool = False


_STATE = _PrewarmState()


def schedule(provider, chat_id, user_id, sandbox_id):
    if not user_id or not chat_id or not sandbox_id or is_evaluation_session(chat_id):
        return
    key = (chat_id, user_id, str(sandbox_id))
    loop = asyncio.get_running_loop()
    with _STATE.guard:
        if _STATE.shutdown or chat_id in _STATE.closing or key in _STATE.jobs:
            return
        # Bound completed admission markers; router providers notify repeatedly.
        if len(_STATE.jobs) >= 1024:
            for old in [old for old, job in _STATE.jobs.items() if job.done()][:256]:
                _STATE.jobs.pop(old, None)
        _STATE.jobs[key] = loop.create_task(_run(provider, chat_id, user_id, str(sandbox_id)))


def _prewarmed_modules(ui):
    modules = ((ui or {}).get("contributes") or {}).get("modules") or []
    return [module for module in modules if (module.get("resource") or {}).get("prewarm") is True]


def _prewarm_targets(db, chat_id, user_id):
    """``(slug, module_id, install_id)`` of every prewarmed module the chat's owner has."""
    if not owners.owns_chat(db, chat_id, user_id):
        return []
    if device_catalog.active():
        sources = [
            (entry["slug"], entry["install_id"])
            for entry in device_catalog.plugin_entries(user_id)
            if entry["enabled"] and entry["callable"]
        ]
    else:
        # Resolving checks access and may unpack the package: only for plugins that prewarm.
        sources = [
            (row.slug, row.install_id)
            for row in visible_installations(db, user_id)
            if _prewarmed_modules(row.ui_contributions)
        ]
    targets = []
    for slug, install_id in sources:
        try:
            selected = installation.resolve(db, slug, user_id, install_id)
        except HTTPException:
            continue
        targets += [
            (selected.slug, module["id"], selected.install_id)
            for module in _prewarmed_modules(selected.ui)
        ]
    return targets


async def _run(provider, chat_id, user_id, sandbox_id):
    with bind(sandbox_id):
        try:
            for slug, module_id, install_id in await run_in_session(
                _prewarm_targets, chat_id, user_id
            ):
                request = WorkerRequest(
                    slug, module_id, user_id, chat_id, install_id=install_id, prewarm=True
                )
                await admission.create(request, provider=provider)
        except Exception as exc:
            logger.info("Resource prewarm skipped for chat=%s: %s", chat_id, type(exc).__name__)
            return False


async def _cancel(task):
    if not task.done():
        task.cancel()
    (result,) = await asyncio.gather(task, return_exceptions=True)
    return result is not False and (
        not isinstance(result, BaseException) or isinstance(result, asyncio.CancelledError)
    )


@asynccontextmanager
async def closing(chat_id):
    with _STATE.guard:
        _STATE.closing[chat_id] = _STATE.closing.get(chat_id, 0) + 1
    try:
        yield
    finally:
        with _STATE.guard:
            _STATE.closing[chat_id] -= 1
            if _STATE.closing[chat_id] == 0:
                _STATE.closing.pop(chat_id)


def resume():
    with _STATE.guard:
        _STATE.shutdown = False


async def stop(chat_id=None):
    if is_evaluation_session(chat_id):
        return True
    if chat_id is None:
        with _STATE.guard:
            _STATE.shutdown = True
    async with closing(chat_id):
        return await _stop(chat_id)


def _warm_targets(db, chat_id):
    """``(resource_id, target)`` of every blank worker; target None when unreadable."""
    query = db.query(store.PluginResource).filter(
        store.PluginResource.status.in_(("warm", "warming"))
    )
    if chat_id is not None:
        query = query.filter_by(chat_id=chat_id)
    targets = []
    for row in query.all():
        try:
            targets.append((row.resource_id, store.descriptor(row)))
        except HTTPException:
            targets.append((row.resource_id, None))
    return targets


def _close_rows(db, resource_ids):
    if resource_ids:
        db.query(store.PluginResource).filter(
            store.PluginResource.resource_id.in_(resource_ids)
        ).update({"status": "closed"}, synchronize_session=False)
        db.commit()


async def _stop(chat_id):
    """Stop starts and blank workers. False forbids returning a dirty sandbox to its pool."""
    with _STATE.guard:
        keys = [key for key in _STATE.jobs if chat_id is None or key[0] == chat_id]
        jobs = [_STATE.jobs.pop(key) for key in keys]
    loop = asyncio.get_running_loop()
    clean = True
    for task in jobs:
        owner = task.get_loop()
        if owner is loop:
            clean = await _cancel(task) and clean
        elif owner.is_running():
            clean = (
                await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_cancel(task), owner))
                and clean
            )
        elif not task.done():
            clean = False
        else:
            try:
                clean = task.result() is not False and clean
            except asyncio.CancelledError:
                pass
            except Exception:
                clean = False
    targets = await run_in_session(_warm_targets, chat_id)
    for resource_id, target in targets:
        if target is None:
            clean = False
            continue
        if target.get("url"):
            try:
                async with httpx.AsyncClient(
                    timeout=3, trust_env=False, headers=target["headers"]
                ) as client:
                    response = await client.post(target["url"] + "/shutdown", json={})
                    response.raise_for_status()
            except httpx.HTTPError:
                clean = False
    await run_in_session(_close_rows, [resource_id for resource_id, _ in targets])
    return clean
