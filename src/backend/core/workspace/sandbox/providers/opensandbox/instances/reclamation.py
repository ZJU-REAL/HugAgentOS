"""Session retirement and exactly-once release of local pool reservations."""

from __future__ import annotations

import asyncio
import os
import time

import core.workspace.sandbox.sessions.registry as session_registry
from core.foundation.config.settings import settings
from core.workspace.sandbox.providers.opensandbox.execd import finish_accounting, logger
from core.workspace.sandbox.providers.opensandbox.models import SandboxSessionRecord
from core.workspace.sandbox.providers.opensandbox.skills import forget_skill_view
from core.workspace.sandbox.spaces import transport as space_transport


class ReclamationMixin:
    async def _protect_queued_snapshots(self, entries) -> None:
        """Renew idle candidates waiting in the snapshot backlog."""
        threshold = settings.sandbox.idle_ttl_s
        slots = asyncio.Semaphore(5)

        async def protect(chat_id, sess):
            if time.monotonic() - sess.last_active_ts < threshold:
                return
            async with slots:
                try:
                    lock = await self._get_session_lock(chat_id)
                    if lock.locked():
                        return
                    async with lock, session_registry.claim(chat_id):
                        if not await self._still_bound(chat_id, sess):
                            return
                        if await session_registry.in_use_elsewhere(chat_id, threshold):
                            return
                        await self._renew(sess)
                        await session_registry.renew_binding(chat_id, str(sess.sandbox.id))
                except Exception as exc:
                    logger.warning("[opensandbox] queued snapshot renewal failed session=%s: %s", chat_id, exc)

        await asyncio.gather(*(protect(chat_id, sess) for chat_id, sess in entries))

    async def _flush_space_copy(self, sess) -> None:
        """Flush synchronized space copy before resetting or destroying a sandbox."""
        try:
            report = await asyncio.wait_for(
                space_transport.get_space_transport().flush(sess.sandbox, sess.user_id, force=True), timeout=120,
            )
            if report.errors:
                logger.warning("[opensandbox] space copy not fully stored before release: %s", report.text())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] space copy flush before release failed: %r", exc)

    async def _destroy_session(self, session_id, sess, *, reuse_sandbox=False):
        from core.capabilities.plugin_resources.workers.prewarm import closing, stop

        async with closing(session_id):
            clean = False
            try:
                await self._close_commands(session_id)
                clean = await stop(session_id)
            except Exception:
                await self._release_session(session_id, sess, reuse_sandbox=False)
                raise
            else:
                await self._release_session(session_id, sess, reuse_sandbox=reuse_sandbox and clean)

    async def _release_session(
        self,
        session_id: str,
        sess: SandboxSessionRecord,
        *,
        reuse_sandbox: bool = False,
        detach_only: bool = False,
    ) -> None:
        """Detach a chat session and return or destroy its container via the originating pool."""
        if self._sessions.get(session_id) is not sess:
            return
        if not detach_only:
            await self._flush_space_copy(sess)
        is_user_pool = sess.pool_source == "user" and bool(sess.user_id)
        reuse_ok = reuse_sandbox and not detach_only and not sess.stale_marked and is_user_pool
        if reuse_ok:
            reuse_ok = await self._wipe_workspace(sess)
            if reuse_ok and os.getenv("DEPLOY_PROFILE") == "kubernetes":
                try:
                    await forget_skill_view(sess.sandbox)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[opensandbox] 清除技能视图记录失败，放弃复用: %r", exc)
                    reuse_ok = False
        if self._sessions.get(session_id) is not sess:
            return
        self._sessions.pop(session_id, None)
        retired_owner = None
        try:
            if not detach_only and sess.pool_source == "attached":
                sandbox_id = str(sess.sandbox.id)
                if await session_registry.lookup(session_id) == sandbox_id:
                    retired_owner = await session_registry.tracked_owner(sandbox_id)
            if not detach_only:
                await session_registry.forget(session_id, str(getattr(sess.sandbox, "id", "")))
        except Exception as exc:
            logger.warning("[opensandbox] retiring session=%s: binding cleanup failed: %s", session_id, exc)
        finally:
            async def return_reservation():
                can_destroy = lambda: not detach_only and session_registry.claim_valid()
                if is_user_pool:
                    await self._jupyter_user_pool.release(
                        sess.user_id, sess.sandbox, reuse=reuse_ok, can_destroy=can_destroy,
                    )
                elif can_destroy():
                    await self._destroy_sandbox(sess.sandbox, expected_owner=retired_owner)

            await finish_accounting(return_reservation())
