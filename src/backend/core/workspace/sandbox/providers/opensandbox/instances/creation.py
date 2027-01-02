"""Create, probe and destroy OpenSandbox instances."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import timedelta
from typing import Any, Optional

import core.workspace.sandbox.sessions.registry as session_registry
from core.foundation.config.settings import settings
from core.foundation.infra.failures import record_best_effort_failure
from core.workspace.sandbox.constants import (
    METADATA_OWNER_KEY,
    METADATA_OWNER_VALUE,
    METADATA_POOL_KIND_KEY,
    METADATA_SKILLS_LAYOUT_KEY,
    METADATA_SKILLS_LAYOUT_VALUE,
)
from core.workspace.sandbox.credentials import credential_mounts
from core.workspace.sandbox.errors import SandboxCapacityExhausted, SandboxConnectError
from core.workspace.sandbox.ownership import WorkspaceLayout, sandbox_user, workspace_layout
from core.workspace.sandbox.path_rules.paths import safe_user_id
from core.workspace.sandbox.providers.opensandbox.capacity.admission import opensandbox_admission
from core.workspace.sandbox.providers.opensandbox.execd import (
    authorize,
    logger,
    repoint_execd_clients,
)
from core.workspace.sandbox.providers.opensandbox.models import SandboxSessionRecord
from core.workspace.sandbox.sessions.metadata import USER_ID_METADATA_KEY
from core.workspace.sandbox.spaces import mounts

# PID 1 of every session sandbox is sandbox-init: it reaps orphans and kills what user
# commands leave behind. The workspace layout and its ownership are not prepared here:
# execd starts before the entrypoint, so a command could arrive first.
# ``_persistent_setup`` prepares the sandbox through execd before its first command.
_INIT_ENTRYPOINT = ["sandbox-init", str(sandbox_user()[0])]
_EXECD_ENVS: dict[str, str] = {"EXECD_API_GRACE_SHUTDOWN": "0s"}


def pool_metadata(kind: str, user_id: Optional[str] = None) -> dict[str, str]:
    """What marks a sandbox as this backend's, and whose it is."""
    metadata = {METADATA_OWNER_KEY: METADATA_OWNER_VALUE, METADATA_POOL_KIND_KEY: kind}
    owner = safe_user_id(user_id) if kind == "jupyter" else ""
    if owner:
        metadata[USER_ID_METADATA_KEY] = owner
        metadata[METADATA_SKILLS_LAYOUT_KEY] = METADATA_SKILLS_LAYOUT_VALUE
    return metadata


class CreationMixin:
    workspace_mount_names = ("myspace", "skills", ".skills")

    def _workspace_layout(self, user_id) -> WorkspaceLayout:
        """Directory conventions of a session; the file-space mixin adds its own."""
        return workspace_layout(safe_user_id(user_id) if user_id else "")

    async def _additional_workspace_mounts(self, user_id):
        if not user_id:
            return [], {}
        return await asyncio.to_thread(mounts.provision_volumes, user_id)

    async def _create_jupyter_sandbox(
        self,
        *,
        from_snapshot_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Any:
        """Create an account sandbox with its authorized file volumes."""
        config = self._make_config()
        extra_volumes, extra_metadata = await self._additional_workspace_mounts(user_id)
        is_k8s = os.getenv("DEPLOY_PROFILE") == "kubernetes"
        if str(user_id or "").startswith("api_ak_"):
            volumes = []
        else:
            credentials = credential_mounts(user_id)
            if is_k8s and any(getattr(volume, "host", None) is not None for volume in credentials):
                raise SandboxConnectError(
                    "Kubernetes does not support host credential mounts; configure a native credential provider"
                )
            volumes = extra_volumes + credentials

        common_kwargs = dict(
            timeout=timedelta(seconds=self._session_expiry_s()),
            entrypoint=list(_INIT_ENTRYPOINT),
            connection_config=config,
            skip_health_check=True,
            volumes=volumes or None,
            metadata={**pool_metadata("jupyter", user_id=user_id), **extra_metadata},
            env=dict(_EXECD_ENVS),
        )
        if is_k8s:
            if not settings.sandbox.cpu or not settings.sandbox.memory:
                raise SandboxConnectError(
                    "Kubernetes sandboxes require SANDBOX_CPU and SANDBOX_MEMORY resource limits"
                )
            common_kwargs["resource"] = {
                "cpu": settings.sandbox.cpu,
                "memory": settings.sandbox.memory,
            }
        try:
            if from_snapshot_id:
                return await self._create_owned_sandbox(
                    snapshot_id=from_snapshot_id, **common_kwargs
                )
            return await self._create_owned_sandbox(self._image, **common_kwargs)
        except SandboxCapacityExhausted:
            raise
        except Exception as e:
            raise SandboxConnectError(f"无法创建 OpenSandbox 持久会话沙盒: {e}") from e

    async def _repoint_execd_direct(self, sbx: Any) -> bool:
        """Repoint execd directly to sandbox-<id>:44772 when reachable on the container network."""
        if (
            os.getenv("DEPLOY_PROFILE") == "kubernetes"
            or not settings.sandbox.opensandbox_direct_execd_enabled
        ):
            return False
        if getattr(self, "_direct_execd_unreachable", False):
            return False
        try:
            from opensandbox.constants import DEFAULT_EXECD_PORT
        except Exception:  # noqa: BLE001
            DEFAULT_EXECD_PORT = 44772  # type: ignore[assignment]

        sbx_id = getattr(sbx, "id", None)
        if not sbx_id:
            return False
        direct = f"sandbox-{sbx_id}:{DEFAULT_EXECD_PORT}"

        has_endpoint = any(
            getattr(getattr(getattr(sbx, attr, None), "execd_endpoint", None), "endpoint", None)
            for attr in (
                "commands",
                "files",
                "_command_service",
                "_filesystem_service",
                "_health_service",
            )
        )
        if not has_endpoint:
            return False
        if not await self._probe_direct_execd(direct):
            self._direct_execd_unreachable = True
            logger.info(
                "[opensandbox] direct execd unreachable (%s); disabling further probes, keeping server proxy",
                direct,
            )
            return False

        if not repoint_execd_clients(sbx, direct):
            return False
        logger.info("[opensandbox] execd repointed direct -> %s (bypass server proxy)", direct)
        return True

    async def _probe_direct_execd(
        self,
        hostport: str,
        *,
        budget_s: float = 6.0,
        interval_s: float = 0.25,
    ) -> bool:
        """Poll direct execd reachability until any HTTP response arrives or budget expires."""
        client, deadline = self._controller.client(), time.monotonic() + budget_s
        request = client.build_request("GET", f"http://{hostport}/", timeout=1.5)
        # The shared client carries the controller key; a sandbox must never see it.
        request.headers.pop("OPEN-SANDBOX-API-KEY", None)
        while True:
            try:
                await client.send(request)
                return True
            except Exception:  # noqa: BLE001
                if time.monotonic() >= deadline:
                    return False
                await asyncio.sleep(interval_s)

    async def _destroy_sandbox(self, sbx: Any, *, expected_owner: Optional[str] = None) -> None:
        """Destroy an unbound container after atomically fencing its old tracker."""
        sandbox_id = str(sbx.id)
        original_owner = expected_owner or self._tracking_owner_token()
        try:
            async with session_registry.destruction_guard(
                sandbox_id, expected_owner=original_owner
            ) as allowed:
                if allowed:
                    await sbx.kill()
                    await self._sandbox_admission().release(sandbox_id)
                else:
                    logger.info("[opensandbox] retained sandbox=%s owned elsewhere", sandbox_id)
        except Exception as exc:
            logger.warning("[opensandbox] destroy deferred sandbox=%s: %s", sandbox_id, exc)
        finally:
            try:
                await sbx.close()
            except Exception as fallback_error:
                record_best_effort_failure(
                    "core.workspace.sandbox.providers.opensandbox.instances.creation:_destroy_sandbox",
                    fallback_error,
                )

    async def _pooled_sandbox_owner(self, sbx: Any) -> Optional[str]:
        """Return the owning session id (or foreign marker) if this pooled sandbox is not free."""
        sandbox_id = getattr(sbx, "id", None)
        if not sandbox_id:
            return None
        bound = await session_registry.bound_session(str(sandbox_id))
        if bound:
            return bound
        if not await self._track_sandbox(str(sandbox_id)):
            return "worker:another-owner"
        return await session_registry.bound_session(str(sandbox_id))

    async def _probe_pooled_sandbox_alive(self, sbx: Any) -> bool:
        """Probe GET /sandboxes/{id}; evict only on confirmed missing/non-running state."""
        sid = getattr(sbx, "id", "?")
        try:
            info = await asyncio.wait_for(
                sbx.get_info(),
                timeout=settings.sandbox.opensandbox_pool_liveness_probe_timeout_s,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[opensandbox] pool liveness probe timeout for %s; keeping (ambiguous)", sid
            )
            return True
        except Exception as e:  # noqa: BLE001
            if self._is_stale_error(e):
                logger.info(
                    "[opensandbox] pool liveness: sandbox %s gone on server (%s); evicting", sid, e
                )
                return False
            logger.warning(
                "[opensandbox] pool liveness probe error for %s (%s); keeping (ambiguous)", sid, e
            )
            return True
        state = (getattr(getattr(info, "status", None), "state", "") or "").lower()
        if state and state != "running":
            logger.info(
                "[opensandbox] pool liveness: sandbox %s state=%s (not running); evicting",
                sid,
                state,
            )
            return False
        return True

    async def _create_session(self, user_id: Optional[str] = None) -> SandboxSessionRecord:
        """Take an account's sandbox from its pool; without an account, create one to throw away."""
        sandbox = await (
            self._jupyter_user_pool.acquire(user_id) if user_id else self._create_jupyter_sandbox()
        )
        now = time.monotonic()
        return SandboxSessionRecord(
            sandbox=sandbox,
            user_id=user_id,
            pool_source="user" if user_id else "general",
            last_renew_ts=now,
            last_active_ts=now,
        )

    async def _create_session_from_snapshot(
        self, snapshot_id: str, user_id: Optional[str] = None
    ) -> SandboxSessionRecord:
        """Start a dedicated persistent session sandbox directly from an OpenSandbox snapshot.

        The restored filesystem is whatever the code of the snapshot's day left, including
        root-owned directories, so setup still runs before the first command.
        """
        sandbox = await self._create_jupyter_sandbox(from_snapshot_id=snapshot_id, user_id=user_id)
        now = time.monotonic()
        return SandboxSessionRecord(
            sandbox=sandbox,
            user_id=user_id,
            setup_done=False,
            last_renew_ts=now,
            last_active_ts=now,
        )

    def _sandbox_admission(self):
        return opensandbox_admission()

    async def _create_owned_sandbox(self, *args, **kwargs):
        """Prevent startup adoption while a new sandbox is being delivered."""
        from opensandbox import Sandbox

        async with session_registry.creation_guard() as token:
            metadata = {**(kwargs.pop("metadata", None) or {}), "hugagent-creation-token": token}
            config, env = kwargs.pop("connection_config"), kwargs.pop("env", None) or {}

            def launch(admitted: dict[str, str]) -> Any:
                return Sandbox.create(
                    *args,
                    metadata=admitted,
                    connection_config=config,
                    env={**env, **authorize(config, admitted)},
                    **kwargs,
                )

            sandbox = await self._sandbox_admission().create(launch, metadata=metadata)
            await self._repoint_execd_direct(sandbox)
            if not await self._track_sandbox(str(sandbox.id)):
                raise SandboxConnectError("sandbox ownership was acquired elsewhere")
            return sandbox
