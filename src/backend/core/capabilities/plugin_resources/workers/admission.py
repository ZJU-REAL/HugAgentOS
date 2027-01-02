"""Start a plugin worker, or hand out one that is already running."""

import asyncio
import json
import os
import secrets
import time
import uuid

from core.capabilities.plugin_resources import installation, owners, store
from core.capabilities.plugin_resources.crypto import decrypt_secret, encrypt_secret
from core.capabilities.plugin_resources.workers import reservation, service
from core.capabilities.plugin_resources.workers.configuration import runtime_configuration
from core.capabilities.plugin_resources.workers.deadlines import arm
from core.capabilities.plugin_resources.workers.reservation import WorkerRequest
from core.foundation.db.threads import run_in_session
from core.foundation.harness.registry.packages import find_module
from core.foundation.harness.registry.resource_owners import resource_owner
from core.workspace.sandbox import factory as sandbox_factory
from core.workspace.sandbox.processes import interactive
from core.workspace.sandbox.processes.completion import interrupt_process
from fastapi import HTTPException

# Start failures whose code is safe and useful to the viewer.
_START_ERRORS = frozenset(
    {
        "chromium_sandbox_unavailable",
        "chromium_runtime_missing",
        "chromium_launch_failed",
        "browser_host_unavailable",
        "runtime_process_failed",
        "runtime_start_timeout",
        "runtime_start_failed",
    }
)


def _check_owner(db, request: WorkerRequest):
    if request.application is None:
        if not owners.owns_chat(db, request.chat_id, request.user_id):
            raise HTTPException(403, "conversation_unavailable")
        return
    if request.chat_id is not None or request.checkpoint_id or request.prewarm:
        raise HTTPException(403, "resource_owner_invalid")
    _check_application(db, request, request.install_id, request.application["revision"])


def _check_application(db, request: WorkerRequest, install_id, revision):
    owners.application_binding(
        db,
        request.user_id,
        request.application["application_key"],
        install_id,
        revision,
        request.application["scope"],
        request.module_id,
    )


def _select(db, request: WorkerRequest):
    """The installation and module to run; an application gets exactly the one it is bound to."""
    application = request.application
    resolve = resource_owner().exact_installation if application else installation.resolve
    selected = resolve(db, request.slug, request.user_id, request.install_id)
    if application and selected.install_id != request.install_id:
        raise HTTPException(403, "resource_installation_mismatch")
    if application and selected.revision != application["revision"]:
        raise HTTPException(409, "plugin_revision_changed")
    module = find_module(selected.ui, request.module_id)
    if module is None or not module.get("resource"):
        raise HTTPException(404, "resource_module_unavailable")
    if application and "resource.attach" not in module.get("grants", []):
        raise HTTPException(403, "resource_attach_not_granted")
    return selected, module


def _checkpoint_state(db, request: WorkerRequest, selected):
    checkpoint = db.get(store.PluginResourceCheckpoint, request.checkpoint_id)
    if (
        checkpoint is None
        or checkpoint.user_id != request.user_id
        or checkpoint.install_id != selected.install_id
    ):
        raise HTTPException(404, "checkpoint_unavailable")
    state = decrypt_secret(checkpoint.state_enc)
    if state is None:
        raise HTTPException(410, "checkpoint_expired")
    return json.loads(state)


def _admission_inputs(db, request: WorkerRequest):
    """Check the owner, resolve the installation and module, and build the runner config."""
    _check_owner(db, request)
    selected, module = _select(db, request)
    config = {
        **runtime_configuration(module["resource"]),
        "token": secrets.token_urlsafe(32),
        "idle_seconds": int(os.getenv("PLUGIN_RESOURCE_IDLE_SECONDS", "1800")),
    }
    if request.checkpoint_id:
        config["checkpoint"] = _checkpoint_state(db, request, selected)
    return selected, module, config


def _reserve(db, selected, request: WorkerRequest):
    """Insert a starting row under the owner lock the caller already holds."""
    reservation.check_quota(db, request.user_id)
    application = request.application or {}
    row = store.PluginResource(
        resource_id=application.get("resource_id") or uuid.uuid4().hex,
        user_id=request.user_id,
        chat_id=request.chat_id,
        application_key=application.get("application_key"),
        instance_id=application.get("instance_id"),
        request_digest=application.get("request_digest"),
        install_id=selected.install_id,
        revision=selected.revision,
        slug=selected.slug,
        module_id=request.module_id,
        scope=application.get("scope") or owners.execution_scope(),
        descriptor=encrypt_secret("{}"),
        status="warming" if request.prewarm else "starting",
        created_at=time.time(),
        expires_at=time.time() + 90,
    )
    session_id = owners.runtime_session(row)
    db.add(row)
    db.commit()
    return service.detached(db, row), session_id


def _recheck(db, selected, request: WorkerRequest):
    """Each wait releases the transaction: installation switches and revocation
    must be noticed before the worker can be adopted."""
    if request.application is not None:
        _check_application(db, request, selected.install_id, selected.revision)
        return
    current = installation.resolve(db, selected.slug, request.user_id, selected.install_id)
    if current.revision != selected.revision:
        raise HTTPException(409, "plugin_revision_changed")


def _admit(db, selected, request: WorkerRequest, *, retry, fresh):
    """One admission attempt under the owner lock.

    Returns ``("adopted", row)`` for a reusable worker, ``("exists", None)`` when
    a prewarm finds one already live, ``("wait", None)`` while another start is
    in flight, or ``("reserved", (row, session_id))`` for a new starting row.
    """
    if retry:
        _recheck(db, selected, request)
    if fresh:
        reservation.lock_owner(db, request.user_id)
        outcome, row = "reserve", None
    elif request.application is None:
        outcome, row = reservation.adopt_once(db, selected, request)
    else:
        outcome, row = resource_owner().reserve(
            db, selected, request.module_id, request.user_id, request.application
        )
    if outcome == "reserve":
        return "reserved", _reserve(db, selected, request)
    if outcome == "adopted":
        return outcome, service.detached(db, row)
    return outcome, None


def _mark(db, resource_id, status, descriptor=None):
    row = db.get(store.PluginResource, resource_id)
    row.status = status
    if descriptor is not None:
        # Retain the exact handle before cleanup so a failed stop is janitor-retryable.
        row.descriptor = encrypt_secret(json.dumps(descriptor))
    db.commit()


def _lifetime(request: WorkerRequest):
    if request.application:
        return 90
    return 300 if request.prewarm else int(os.getenv("PLUGIN_RESOURCE_TTL_SECONDS", "86400"))


def _activate(db, resource_id, request: WorkerRequest, descriptor):
    service.validate_binding(db, db.get(store.PluginResource, resource_id), request.user_id)
    updated = (
        db.query(store.PluginResource)
        .filter_by(resource_id=resource_id, status="warming" if request.prewarm else "starting")
        .update(
            {
                "descriptor": encrypt_secret(json.dumps(descriptor)),
                "status": "warm" if request.prewarm else "active",
                "expires_at": time.time() + _lifetime(request),
            },
            synchronize_session=False,
        )
    )
    db.commit()
    if updated != 1:
        raise HTTPException(410, "resource_start_cancelled")


def _observe_started(db, resource_id):
    row = db.get(store.PluginResource, resource_id)
    resource_owner().observe(db, row, "resource", "ok")
    return store.public(row)


async def _worker_alive(row, provider, chat_id):
    target = store.descriptor(row)
    if (
        target.get("sandbox_id") != await provider.current_sandbox_id(chat_id)
        or target.get("provider") != provider.name
    ):
        return False
    try:
        state = await service.request(row, "/state")
    except HTTPException:
        return False
    return not state.get("closed")


def _authorized_public(db, resource_id, user_id):
    return store.public(service.authorized(db, resource_id, user_id))


def _existing(db, resource_id, request: WorkerRequest):
    row = service.authorized(db, resource_id, request.user_id)
    if (row.chat_id, row.slug, row.module_id) != (request.chat_id, request.slug, request.module_id):
        raise HTTPException(403, "resource_binding_mismatch")
    return service.detached(db, row)


async def _admission(selected, request: WorkerRequest, provider):
    """Wait for a place: ``(reserved row, session id)`` to start in, or ``(None, answer)``."""
    deadline = time.monotonic() + (95 if request.application else 90)
    retry = fresh = False
    while True:
        outcome, value = await run_in_session(_admit, selected, request, retry=retry, fresh=fresh)
        retry = True
        if outcome == "exists":
            return None, None
        if outcome == "reserved":
            return value
        if outcome == "adopted":
            if request.application is not None:
                return None, store.public(value)
            if await _worker_alive(value, provider, request.chat_id):
                return None, await run_in_session(
                    _authorized_public, value.resource_id, request.user_id
                )
            await service.close(value)
            # A dead warm worker has performed no user actions; reserve a fresh one.
            fresh = True
            continue
        if time.monotonic() >= deadline:
            raise HTTPException(
                503,
                "resource_start_pending" if request.application else "resource_prewarm_timeout",
            )
        await asyncio.sleep(0.05)


async def _confirm(row, session_id, request: WorkerRequest, provider, descriptor):
    """Publish the started worker; one that lost its binding meanwhile is stopped."""
    try:
        await run_in_session(_activate, row.resource_id, request, descriptor)
        if request.application:
            await arm(row.resource_id)
    except BaseException:
        if request.application:
            await run_in_session(_mark, row.resource_id, "closing", descriptor)
            try:
                await service.close(row)
            except Exception:
                pass
        else:
            await interrupt_process(
                provider,
                descriptor["process_id"],
                session_id=session_id,
                user_id=request.user_id,
            )
            await run_in_session(_mark, row.resource_id, "closed")
        raise


async def create(request: WorkerRequest, *, resource_id=None, provider=None):
    """Start (or adopt) a worker; ``resource_id`` returns to one the user already has.

    Every database step runs on a session of its own; the owner lock is only
    held inside one step, so no connection waits on a runner or the sandbox.
    A prewarm that finds a live worker returns None.
    """
    if resource_id:
        row = await run_in_session(_existing, resource_id, request)
        await service.request(row, "/state")
        return store.public(row)
    selected, module, config = await run_in_session(_admission_inputs, request)
    await service.reconcile(request.user_id)
    provider = provider or sandbox_factory.get_sandbox_provider()
    row, value = await _admission(selected, request, provider)
    if row is None:
        return value
    try:
        descriptor = await interactive.launch(
            provider, selected, module, request.user_id, value, config
        )
    except BaseException as exc:
        await run_in_session(_mark, row.resource_id, "closed")
        if not isinstance(exc, Exception):
            raise
        known = isinstance(exc, ValueError) and str(exc) in _START_ERRORS
        code = str(exc) if known else type(exc).__name__
        raise HTTPException(503, "resource_runtime_unavailable: " + code) from exc
    await _confirm(row, value, request, provider, descriptor)
    return await run_in_session(_observe_started, row.resource_id)
