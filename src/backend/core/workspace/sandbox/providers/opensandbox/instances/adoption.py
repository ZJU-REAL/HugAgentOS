"""Reclaim owned instances after backend restart."""

from __future__ import annotations

from typing import Any

import core.workspace.sandbox.sessions.registry as session_registry
from core.workspace.sandbox.constants import (
    METADATA_OWNER_KEY,
    METADATA_OWNER_VALUE,
    METADATA_POOL_KIND_KEY,
    METADATA_SKILLS_LAYOUT_KEY,
    METADATA_SKILLS_LAYOUT_VALUE,
)
from core.workspace.sandbox.providers.opensandbox.execd import connect, logger
from core.workspace.sandbox.sessions.metadata import USER_ID_METADATA_KEY


class AdoptionMixin:
    async def _adopt_existing_sandboxes(self) -> None:
        """Adopt explicitly owned, unbound sandboxes; leave other clients alone."""
        stats = {
            "adopted_jupyter": 0,
            "skipped_bound": 0,
            "killed_invalid": 0,
            "killed_dead": 0,
            "killed_overflow": 0,
        }
        async for mgr, info in self._iter_server_sandbox_infos():
            await self._classify_and_adopt(mgr, info, stats)
        logger.info(
            "[opensandbox] sandbox adoption complete: adopted jupyter=%d; left to sessions=%d; "
            "killed invalid=%d dead=%d overflow=%d",
            stats["adopted_jupyter"],
            stats["skipped_bound"],
            stats["killed_invalid"],
            stats["killed_dead"],
            stats["killed_overflow"],
        )

    async def _classify_and_adopt(self, mgr: Any, info: Any, stats: dict[str, int]) -> None:
        """Classify and adopt or retire one sandbox without aborting the batch on error."""
        try:
            state = (getattr(info.status, "state", None) or "").lower()
            metadata = info.metadata or {}
            if metadata.get(METADATA_OWNER_KEY) != METADATA_OWNER_VALUE:
                return
            creation_token = metadata.get("hugagent-creation-token")
            if creation_token and await session_registry.creation_pending(creation_token):
                return
            if state != "running":
                if await self._kill_by_id(mgr, info.id, reason=f"non-running state={state}"):
                    stats["killed_dead"] += 1
                return
            owner_session = await session_registry.bound_session(str(info.id))
            if owner_session:
                stats["skipped_bound"] += 1
                logger.info(
                    "[opensandbox] adopt: sandbox %s still bound to session %s; leaving it to that session",
                    info.id,
                    owner_session,
                )
                return

            kind_tag = metadata.get(METADATA_POOL_KIND_KEY)
            user_tag = metadata.get(USER_ID_METADATA_KEY)
            invalid_reason = None
            if kind_tag != "jupyter":
                logger.warning(
                    "[opensandbox] adopt: own sandbox %s has pool-kind %r, killing",
                    info.id,
                    kind_tag,
                )
                invalid_reason = f"unadoptable pool-kind {kind_tag!r}"
            elif not user_tag:
                invalid_reason = "jupyter sandbox missing user-id tag"
            elif metadata.get(METADATA_SKILLS_LAYOUT_KEY) != METADATA_SKILLS_LAYOUT_VALUE:
                invalid_reason = "jupyter sandbox uses an outdated skill layout"
            if invalid_reason:
                if await self._kill_by_id(mgr, info.id, reason=invalid_reason):
                    stats["killed_invalid"] += 1
                return

            if not await self._track_sandbox(str(info.id)):
                return
            try:
                sbx = await connect(info.id, self._make_config(), metadata=metadata)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[opensandbox] adopt: connect %s failed (%s), retaining container", info.id, exc
                )
                await session_registry.untrack(str(info.id), self._tracking_owner_token())
                self._tracking_ids.discard(str(info.id))
                return

            await self._repoint_execd_direct(sbx)
            if not await self._jupyter_user_pool.adopt(user_tag, sbx):
                await self._destroy_sandbox(sbx)
                stats["killed_overflow"] += 1
                return
            stats["adopted_jupyter"] += 1
            logger.info(
                "[opensandbox] adopt: claimed jupyter sandbox %s for user=%s", info.id, user_tag
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[opensandbox] adopt: classifying %s failed: %s", getattr(info, "id", "?"), exc
            )

    async def _kill_by_id(self, mgr: Any, sandbox_id: str, *, reason: str) -> bool:
        """Startup cleanup using the same binding and tracker fence as retirement."""
        try:
            async with session_registry.destruction_guard(
                str(sandbox_id),
                expected_owner=self._tracking_owner_token(),
            ) as allowed:
                if not allowed:
                    logger.info(
                        "[opensandbox] startup retained sandbox=%s owned elsewhere", sandbox_id
                    )
                    return False
                logger.info("[opensandbox] kill sandbox %s: %s", sandbox_id, reason)
                await mgr.kill_sandbox(sandbox_id)
                await self._sandbox_admission().release(str(sandbox_id))
                return True
        except Exception as exc:
            logger.warning("[opensandbox] kill sandbox %s failed: %s", sandbox_id, exc)
            return False
