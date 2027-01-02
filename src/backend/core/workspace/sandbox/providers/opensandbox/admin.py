"""Read-only OpenSandbox instance and pool queries."""

from __future__ import annotations

import os
from typing import Any, Optional

import core.workspace.sandbox.sessions.registry as session_registry
from core.foundation.config.settings import settings
from core.workspace.sandbox.constants import (
    METADATA_OWNER_KEY,
    METADATA_OWNER_VALUE,
    METADATA_POOL_KIND_KEY,
)
from core.workspace.sandbox.processes.dispatch import on_service_loop
from core.workspace.sandbox.protocol import SandboxAdminCapabilities, SandboxInfo
from core.workspace.sandbox.providers.opensandbox.connection import iter_sandboxes
from core.workspace.sandbox.sessions.metadata import USER_ID_METADATA_KEY


class AdminMixin:
    def admin_capabilities(self) -> SandboxAdminCapabilities:
        return SandboxAdminCapabilities(
            provider=self.name,
            can_list=True,
            can_inspect=True,
            can_pool_stats=True,
            can_snapshots=settings.sandbox.opensandbox_snapshot_enabled,
        )

    @on_service_loop
    async def admin_list_sandboxes(self) -> list[SandboxInfo]:
        """Authoritative controller inventory across all backend workers."""
        out: list[SandboxInfo] = []
        async for _mgr, info in self._iter_server_sandbox_infos():
            metadata = info.metadata or {}
            owner = metadata.get(METADATA_OWNER_KEY)
            owned = owner == METADATA_OWNER_VALUE
            state = (getattr(getattr(info, "status", None), "state", "") or "").lower()
            if state != "running":
                continue
            sandbox_id = str(info.id)
            bound = await session_registry.bound_session(sandbox_id) if owned else None
            tracker = await session_registry.tracked_owner(sandbox_id) if owned else None
            managed = owned and bool(bound or tracker)
            out.append(
                SandboxInfo(
                    sandbox_id=sandbox_id,
                    session_id=bound,
                    user_id=metadata.get(USER_ID_METADATA_KEY),
                    pool_kind=metadata.get(METADATA_POOL_KIND_KEY),
                    state="pooled-idle" if tracker and not bound else state,
                    owner_tag=owner,
                    backend_managed=managed,
                    ownership=(
                        None
                        if managed
                        else ("self-orphan" if owned else ("external" if owner else "untagged"))
                    ),
                    extra={"inventory_source": "controller"},
                )
            )
        return out

    def _iter_server_sandbox_infos(self) -> Any:
        return iter_sandboxes(self._make_config())

    @on_service_loop
    async def admin_get_sandbox(self, sandbox_id: str) -> Optional[SandboxInfo]:
        instances = await self.admin_list_sandboxes()
        return next((item for item in instances if item.sandbox_id == sandbox_id), None)

    def admin_pool_stats(self) -> dict:
        sessions = list(self._sessions.values())
        return {
            "scope": "worker",
            "worker_pid": os.getpid(),
            "sessions": len(sessions),
            # Sandboxes without an account are never kept idle; the zeros keep the report's shape.
            "general": {
                "jupyter": {
                    "idle": 0,
                    "in_flight": sum(sess.pool_source == "general" for sess in sessions),
                    "min_idle": 0,
                    "max_idle": settings.sandbox.opensandbox_pool_jupyter_max_idle,
                }
            },
            "jupyter_user": self._jupyter_user_pool.stats(),
        }
