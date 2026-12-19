"""OpenSandbox session/snapshot/creation methods (mixin)."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import timedelta
from typing import Any, Optional

import core.sandbox.sessions.registry as session_registry
from core.config.settings import settings
from core.sandbox.constants import SANDBOX_RUN_GID, SANDBOX_RUN_UID
from core.sandbox.credential_dispatch import credential_mounts
from core.sandbox.errors import SandboxCapacityExhausted, SandboxConnectError
from core.sandbox.providers.opensandbox.models import SandboxSessionRecord as _Session
from core.sandbox.providers.opensandbox.runtime import logger
from core.sandbox.providers.opensandbox.volumes import _pool_metadata
from core.sandbox.workspace.identity import safe_user_id

_INIT_ENTRYPOINT = ["sandbox-init", str(SANDBOX_RUN_UID)]
_EXECD_ENVS: dict[str, str] = {"EXECD_API_GRACE_SHUTDOWN": "0s"}
_SETUP_ENTRYPOINT = [
    "/bin/sh",
    "-c",
    "mkdir -p /workspace/scratch 2>/dev/null; "
    'if [ -n "$JX_MYSPACE_UID" ]; then '
    '[ -d "/workspace/myspace/$JX_MYSPACE_UID" ] || '
    f"install -d -o {SANDBOX_RUN_UID} -g {SANDBOX_RUN_GID} "
    '"/workspace/myspace/$JX_MYSPACE_UID" 2>/dev/null; '
    "if [ -L /myspace ] || [ ! -e /myspace ]; then "
    'rm -f /myspace; ln -s "/workspace/myspace/$JX_MYSPACE_UID" /myspace 2>/dev/null; '
    "fi; "
    "fi; "
    f"exec sandbox-init {SANDBOX_RUN_UID}",
]


class _OpenSandboxCreationMixin:
    workspace_mount_names = ("myspace", "skills", ".skills")

    def _session_entrypoint(self, user_id):
        return _SETUP_ENTRYPOINT if user_id else _INIT_ENTRYPOINT

    async def _additional_workspace_mounts(self, user_id):
        from core.files.spaces.mounts import provision_volumes

        if not user_id:
            return [], {}
        return await asyncio.to_thread(provision_volumes, user_id)

    async def _create_jupyter_sandbox(
        self, *, from_snapshot_id: Optional[str] = None, user_id: Optional[str] = None,
    ) -> Any:
        """Create an account sandbox with its authorized file volumes."""
        config = self._make_config()
        extra_volumes, extra_metadata = await self._additional_workspace_mounts(user_id)
        is_k8s = os.getenv("DEPLOY_PROFILE") == "kubernetes"
        if str(user_id or "").startswith("api_ak_"):
            volumes = []
        elif is_k8s:
            credentials = credential_mounts(user_id)
            if any(getattr(volume, "host", None) is not None for volume in credentials):
                raise SandboxConnectError(
                    "Kubernetes does not support host credential mounts; configure a native credential provider"
                )
            volumes = extra_volumes + credentials
        else:
            volumes = extra_volumes + credential_mounts(user_id)

        setup_uid = safe_user_id(user_id) if user_id else ""
        common_kwargs = dict(
            timeout=timedelta(seconds=self._session_expiry_s()),
            entrypoint=self._session_entrypoint(setup_uid),
            connection_config=config,
            skip_health_check=True,
            volumes=volumes or None,
            metadata={**_pool_metadata("jupyter", user_id=user_id), **extra_metadata},
            env=dict(_EXECD_ENVS),
        )
        if is_k8s:
            if not settings.sandbox.cpu or not settings.sandbox.memory:
                raise SandboxConnectError(
                    "Kubernetes sandboxes require SANDBOX_CPU and SANDBOX_MEMORY resource limits"
                )
            common_kwargs["resource"] = {"cpu": settings.sandbox.cpu, "memory": settings.sandbox.memory}
        if setup_uid:
            common_kwargs["env"]["JX_MYSPACE_UID"] = setup_uid
        try:
            if from_snapshot_id:
                sbx = await self._create_owned_sandbox(snapshot_id=from_snapshot_id, **common_kwargs)
            else:
                sbx = await self._create_owned_sandbox(self._image, **common_kwargs)
        except SandboxCapacityExhausted:
            raise
        except Exception as e:
            raise SandboxConnectError(f"无法创建 OpenSandbox 持久会话沙盒: {e}") from e

        if setup_uid:
            try:
                sbx._jx_setup_done = True  # type: ignore[attr-defined]
                sbx._jx_myspace_uid = setup_uid  # type: ignore[attr-defined]
            except Exception as fallback_error:  # noqa: BLE001
                from core.infra.failures import record_best_effort_failure
                record_best_effort_failure("core.sandbox.providers.opensandbox.creation:_create_jupyter_sandbox", fallback_error)
        return sbx

    async def _repoint_execd_direct(self, sbx: Any) -> bool:
        """Repoint execd directly to sandbox-<id>:44772 when reachable on the container network."""
        if os.getenv("DEPLOY_PROFILE") == "kubernetes" or not settings.sandbox.opensandbox_direct_execd_enabled:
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
            for attr in ("commands", "files", "_command_service", "_filesystem_service", "_health_service")
        )
        if not has_endpoint:
            return False
        if not await self._probe_direct_execd(direct):
            self._direct_execd_unreachable = True
            logger.info("[opensandbox] direct execd unreachable (%s); disabling further probes, keeping server proxy", direct)
            return False

        from core.sandbox.providers.opensandbox.transport import repoint_execd_clients

        if not repoint_execd_clients(sbx, direct):
            return False
        logger.info("[opensandbox] execd repointed direct -> %s (bypass server proxy)", direct)
        return True

    async def _probe_direct_execd(
        self, hostport: str, *, budget_s: float = 6.0, interval_s: float = 0.25,
    ) -> bool:
        """Poll direct execd reachability until any HTTP response arrives or budget expires."""
        client, deadline = self._get_http_client(), time.monotonic() + budget_s
        while True:
            try:
                await client.get(f"http://{hostport}/", timeout=1.5)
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
            async with session_registry.destruction_guard(sandbox_id, expected_owner=original_owner) as allowed:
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
                from core.infra.failures import record_best_effort_failure
                record_best_effort_failure("core.sandbox.providers.opensandbox.creation:_destroy_sandbox", fallback_error)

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
                sbx.get_info(), timeout=settings.sandbox.opensandbox_pool_liveness_probe_timeout_s,
            )
        except asyncio.TimeoutError:
            logger.warning("[opensandbox] pool liveness probe timeout for %s; keeping (ambiguous)", sid)
            return True
        except Exception as e:  # noqa: BLE001
            if self._is_stale_error(e):
                logger.info("[opensandbox] pool liveness: sandbox %s gone on server (%s); evicting", sid, e)
                return False
            logger.warning("[opensandbox] pool liveness probe error for %s (%s); keeping (ambiguous)", sid, e)
            return True
        state = (getattr(getattr(info, "status", None), "state", "") or "").lower()
        if state and state != "running":
            logger.info("[opensandbox] pool liveness: sandbox %s state=%s (not running); evicting", sid, state)
            return False
        return True

    async def _create_session(self, user_id: Optional[str] = None) -> _Session:
        """Route account sessions to their user pool; anonymous sessions use the general pool."""
        use_user_pool = bool(user_id)
        sandbox = await (self._jupyter_user_pool.acquire(user_id) if use_user_pool else self._pool.acquire("jupyter"))
        now = time.monotonic()
        return _Session(
            sandbox=sandbox, user_id=user_id, pool_source="user" if use_user_pool else "general",
            last_renew_ts=now, last_active_ts=now,
        )

    async def _create_session_from_snapshot(self, snapshot_id: str, user_id: Optional[str] = None) -> _Session:
        """Start a dedicated persistent session sandbox directly from an OpenSandbox snapshot."""
        sandbox = await self._create_jupyter_sandbox(from_snapshot_id=snapshot_id, user_id=user_id)
        now = time.monotonic()
        return _Session(sandbox=sandbox, user_id=user_id, setup_done=True, last_renew_ts=now, last_active_ts=now)

    def _sandbox_admission(self):
        from core.sandbox.providers.opensandbox.admission import opensandbox_admission

        return opensandbox_admission()

    async def _create_owned_sandbox(self, *args, **kwargs):
        """Prevent startup adoption while a new sandbox is being delivered."""
        from opensandbox import Sandbox

        async with session_registry.creation_guard() as token:
            metadata = {**(kwargs.pop("metadata", None) or {}), "hugagent-creation-token": token}
            sandbox = await self._sandbox_admission().create(
                lambda admitted: Sandbox.create(*args, metadata=admitted, **kwargs),
                metadata=metadata,
            )
            await self._repoint_execd_direct(sandbox)
            if not await self._track_sandbox(str(sandbox.id)):
                raise SandboxConnectError("sandbox ownership was acquired elsewhere")
            return sandbox
