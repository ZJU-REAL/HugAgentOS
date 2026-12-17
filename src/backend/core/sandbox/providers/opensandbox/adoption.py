"""Reclaim owned instances after backend restart."""

from __future__ import annotations

from typing import Any

import core.sandbox.sessions.registry as session_registry
from core.sandbox.providers.opensandbox.runtime import (
    logger,
)
from core.sandbox.constants import (
    METADATA_OWNER_KEY,
    METADATA_OWNER_VALUE,
    METADATA_POOL_KIND_KEY,
    METADATA_SKILLS_LAYOUT_KEY,
    METADATA_SKILLS_LAYOUT_VALUE,
)
from core.sandbox.sessions.metadata import USER_ID_METADATA_KEY


class _OpenSandboxAdoptionMixin:
    async def _adopt_existing_sandboxes(self) -> None:
        """Adopt explicitly owned, unbound sandboxes; leave other clients alone."""
        stats = {
            "adopted_jupyter": 0,
            "skipped_bound": 0,
            "killed_invalid": 0,
            "killed_dead": 0,
            "killed_overflow": 0,
        }
        # Page through all sandboxes (scaffolding reused from _iter_server_sandbox_infos: create mgr / paginate / dedupe / close).
        async for mgr, info in self._iter_server_sandbox_infos():
            await self._classify_and_adopt(mgr, info, stats)

        logger.info(
            "[opensandbox] sandbox adoption complete: "
            "adopted jupyter=%d; left to sessions=%d; "
            "killed invalid=%d dead=%d overflow=%d",
            stats["adopted_jupyter"],
            stats["skipped_bound"],
            stats["killed_invalid"],
            stats["killed_dead"],
            stats["killed_overflow"],
        )

    async def _classify_and_adopt(
        self,
        mgr: Any,
        info: Any,
        stats: dict[str, int],
    ) -> None:
        """Classify + act on a single sandbox. Errors are logged as warnings, never raised — one bad sandbox must not block the whole batch."""
        from opensandbox import Sandbox

        try:
            state = (getattr(info.status, "state", None) or "").lower()
            metadata = info.metadata or {}
            owner_tag = metadata.get(METADATA_OWNER_KEY)
            if owner_tag != METADATA_OWNER_VALUE:
                # Another owner's sandbox (another deployment, or a module's own
                # controller-managed computers) is never adopted or reaped here.
                return
            creation_token = metadata.get("hugagent-creation-token")
            if creation_token and await session_registry.creation_pending(creation_token):
                return  # The creator has not yet delivered this instance.
            kind_tag = metadata.get(METADATA_POOL_KIND_KEY)

            # 1. Dead owned sandbox → guarded cleanup
            if state != "running":
                if await self._kill_by_id(mgr, info.id, reason=f"non-running state={state}"):
                    stats["killed_dead"] += 1
                return

            if await session_registry.bound_session(str(info.id)):
                stats["skipped_bound"] += 1
                return

            # 2. Our own sandbox → adopt. Only user-bound jupyter sandboxes have a
            # pool to return to; "light" ones were left by the retired light pool.
            if kind_tag != "jupyter":
                logger.warning(
                    "[opensandbox] adopt: own sandbox %s has pool-kind %r, killing",
                    info.id, kind_tag,
                )
                if await self._kill_by_id(mgr, info.id, reason=f"unadoptable pool-kind {kind_tag!r}"):
                    stats["killed_invalid"] += 1
                return

            # Persistent sandboxes require an explicit user owner so adoption
            # cannot assign private mounts to another account.
            user_tag = metadata.get(USER_ID_METADATA_KEY)
            if not user_tag:
                if await self._kill_by_id(
                    mgr,
                    info.id,
                    reason="jupyter sandbox missing user-id tag",
                ):
                    stats["killed_invalid"] += 1
                return
            # Created under an older skill layout (whole shared dir at
            # /workspace/skills, or the shared dir at the old /workspace/skills_shared):
            # its mounts no longer match the views. Mounts can't be changed after
            # creation, so drop it.
            if metadata.get(METADATA_SKILLS_LAYOUT_KEY) != METADATA_SKILLS_LAYOUT_VALUE:
                if await self._kill_by_id(
                    mgr, info.id, reason="jupyter sandbox uses an outdated skill layout"
                ):
                    stats["killed_invalid"] += 1
                return
            # 仍绑在会话上的容器不是无主的，收进空闲池就会被按空闲回收掉——而会话
            # 那边还在用它。绑定活在 session_registry 里（跨进程、比空闲窗口活得
            # 久），重启并不会让它消失，所以这里原样留着：会话下一轮照登记 attach
            # 回来。真没人来接，服务端自己的 TTL 会收走。
            owner_session = await session_registry.bound_session(info.id)
            if owner_session:
                stats["skipped_bound"] += 1
                logger.info(
                    "[opensandbox] adopt: sandbox %s still bound to session %s; "
                    "leaving it to that session",
                    info.id,
                    owner_session,
                )
                return

            if not await self._track_sandbox(str(info.id)):
                return  # Another live worker already owns this idle handle.
            try:
                sbx = await Sandbox.connect(
                    info.id,
                    connection_config=self._make_config(),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[opensandbox] adopt: connect %s failed (%s), retaining container",
                    info.id, exc,
                )
                await session_registry.untrack(str(info.id), self._tracking_owner_token())
                self._tracking_ids.discard(str(info.id))
                return

            # Direct-connect to execd (bypasses the server proxy's ~3s/request overhead); falls back automatically when unreachable.
            await self._repoint_execd_direct(sbx)

            ok = await self._jupyter_user_pool.adopt(user_tag, sbx)
            if not ok:
                await self._destroy_sandbox(sbx)
                stats["killed_overflow"] += 1
                return
            stats["adopted_jupyter"] += 1
            logger.info(
                "[opensandbox] adopt: claimed jupyter sandbox %s for user=%s",
                info.id,
                user_tag,
            )

        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[opensandbox] adopt: classifying %s failed: %s",
                getattr(info, "id", "?"),
                exc,
            )

    async def _kill_by_id(self, mgr: Any, sandbox_id: str, *, reason: str) -> bool:
        """Startup cleanup uses the same binding and tracker fence as retirement."""
        try:
            async with session_registry.destruction_guard(
                str(sandbox_id), expected_owner=self._tracking_owner_token(),
            ) as allowed:
                if not allowed:
                    logger.info("[opensandbox] startup retained sandbox=%s owned elsewhere", sandbox_id)
                    return False
                logger.info("[opensandbox] kill sandbox %s: %s", sandbox_id, reason)
                await mgr.kill_sandbox(sandbox_id)
                await self._sandbox_admission().release(str(sandbox_id))
                return True
        except Exception as exc:
            logger.warning("[opensandbox] kill sandbox %s failed: %s", sandbox_id, exc)
            return False
