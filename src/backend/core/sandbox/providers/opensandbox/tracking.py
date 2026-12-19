"""Shared process tracking and reconciliation, independent of snapshot enablement."""

from __future__ import annotations

import time
import uuid

import core.sandbox.sessions.registry as session_registry
from core.config.settings import settings
from core.sandbox.errors import SandboxNotFoundError
from core.sandbox.providers.opensandbox.runtime import logger, raise_sandbox_http_error
from core.sandbox.sessions.metadata import USER_ID_METADATA_KEY


class _OpenSandboxTrackingMixin:
    def _tracking_owner_token(self):
        if not hasattr(self, "_tracking_token"):
            self._tracking_token = uuid.uuid4().hex
            self._tracking_ids = set()
        return self._tracking_token

    async def _track_sandbox(self, sandbox_id):
        if not await session_registry.track(sandbox_id, self._tracking_owner_token()):
            return False
        self._tracking_ids.add(str(sandbox_id))
        return True

    async def _refresh_tracking(self):
        token = self._tracking_owner_token()
        live = {str(sbx.id) for _, sbx in self._pool.idle_sandboxes()}
        live |= {str(sbx.id) for _, sbx, _ in self._jupyter_user_pool.idle_sandboxes()}
        for chat, sess in list(self._sessions.items()):
            if sess.pool_source != "attached" and await session_registry.lookup(chat) == str(sess.sandbox.id):
                live.add(str(sess.sandbox.id))
        for sandbox_id in self._tracking_ids - live:
            await session_registry.untrack(sandbox_id, token)
        self._tracking_ids.intersection_update(live)
        for sandbox_id in live:
            await self._track_sandbox(sandbox_id)

    async def _reconcile_sessions(self):
        """Drop local reservations when another worker retired the binding."""
        await self._refresh_tracking()
        count = 0
        for chat, sess in list(self._sessions.items()):
            lock = await self._get_session_lock(chat)
            if lock.locked():
                continue
            try:
                async with lock, session_registry.claim(chat):
                    if self._sessions.get(chat) is not sess:
                        continue
                    if await session_registry.lookup(chat) != str(sess.sandbox.id):
                        await self._release_session(chat, sess, detach_only=True)
                        count += 1
                    elif not settings.sandbox.opensandbox_snapshot_enabled:
                        try:
                            await self._confirm_sandbox_exists(str(sess.sandbox.id))
                        except SandboxNotFoundError:
                            await self._destroy_session(chat, sess)
                            count += 1
            except Exception as exc:
                logger.warning("[opensandbox] reconcile session=%s failed: %s", chat, exc)
        await self._refresh_tracking()
        return count

    async def _confirm_sandbox_exists(self, sandbox_id):
        resp = await self._get_http_client().get(f"{self._domain.rstrip('/')}/v1/sandboxes/{sandbox_id}")
        raise_sandbox_http_error(resp, str(sandbox_id), "sandbox metadata query failed", include_body=False)

    async def _discover_idle_sessions(self):
        """Attach idle shared bindings owned by other workers so maintenance can park them."""
        for chat, sandbox_id, active_at in await session_registry.bindings():
            if chat in self._sessions or time.time() - active_at < settings.sandbox.idle_ttl_s:
                continue
            lock = await self._get_session_lock(chat)
            if lock.locked():
                continue
            try:
                async with lock, session_registry.claim(chat):
                    if await session_registry.lookup(chat) != sandbox_id:
                        continue
                    resp = await self._get_http_client().get(f"{self._domain.rstrip('/')}/v1/sandboxes/{sandbox_id}")
                    if resp.status_code == 404 and resp.json().get("code") == "DOCKER::SANDBOX_NOT_FOUND":
                        await session_registry.forget(chat, sandbox_id)
                        continue
                    resp.raise_for_status()
                    user_id = (resp.json().get("metadata") or {}).get(USER_ID_METADATA_KEY)
                    session = await self._attach_session(sandbox_id, user_id)
                    if session is not None:
                        session.last_active_ts = time.monotonic() - max(0, time.time() - active_at)
                        self._sessions[chat] = session
            except Exception as exc:
                logger.warning("sandbox discovery deferred chat=%s: %s", chat, exc)
