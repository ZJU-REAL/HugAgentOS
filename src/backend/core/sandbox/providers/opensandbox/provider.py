from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

import core.sandbox.sessions.registry as session_registry
from core.config.settings import settings
from core.sandbox.errors import SandboxError, SandboxFileTooLargeError
from core.sandbox.processes.dispatch import _on_service_loop
from core.sandbox.protocol import ProcessRequest
from core.sandbox.providers._cloud_base import CloudSandboxMixin
from core.sandbox.providers.opensandbox.admin import _OpenSandboxAdminMixin
from core.sandbox.providers.opensandbox.adoption import _OpenSandboxAdoptionMixin
from core.sandbox.providers.opensandbox.connection import _OpenSandboxConnectionMixin
from core.sandbox.providers.opensandbox.creation import _OpenSandboxCreationMixin
from core.sandbox.providers.opensandbox.execution import _OpenSandboxExecMixin
from core.sandbox.providers.opensandbox.lifecycle import _OpenSandboxLifecycleMixin
from core.sandbox.providers.opensandbox.models import SandboxSessionRecord as _Session
from core.sandbox.providers.opensandbox.pool import SandboxPool
from core.sandbox.providers.opensandbox.runtime import logger, write_file
from core.sandbox.providers.opensandbox.snapshots import _OpenSandboxSnapshotsMixin
from core.sandbox.providers.opensandbox.user_pool import _JupyterUserPool
from core.sandbox.providers.session_locks import SessionLockMixin
from core.sandbox.workspace.streams import stream_to_file


class OpenSandboxProvider(
    CloudSandboxMixin,
    _OpenSandboxCreationMixin,
    _OpenSandboxSnapshotsMixin,
    _OpenSandboxLifecycleMixin,
    _OpenSandboxExecMixin,
    _OpenSandboxAdminMixin,
    _OpenSandboxAdoptionMixin,
    _OpenSandboxConnectionMixin,
    SessionLockMixin,
):
    name = "opensandbox"
    runs_on_host = False
    _service_loop: Optional[asyncio.AbstractEventLoop] = None

    def __init__(self) -> None:
        try:
            from opensandbox import Sandbox  # noqa: F401
        except ImportError as e:
            raise SandboxError(
                "未安装 opensandbox SDK，请在 requirements 中加入 'opensandbox>=0.1.15' 并重建镜像"
            ) from e

        s = settings.sandbox
        self._domain = s.opensandbox_domain.rstrip("/")
        if not self._domain.startswith(("http://", "https://")):
            self._domain = "http://" + self._domain
        self._api_key = s.opensandbox_api_key
        self._image = s.opensandbox_image
        self._ttl_s = s.idle_ttl_s
        self._snapshot_expiry_grace_s = 60 + s.opensandbox_request_timeout_s
        self._snapshot_expiry_enabled = s.opensandbox_snapshot_enabled
        self._snapshot_capacity = max(1, s.opensandbox_pool_max_total)
        self._ready_timeout_s = s.opensandbox_ready_timeout_s
        self._request_timeout_s = s.opensandbox_request_timeout_s
        self._renew_min_interval_s = 60

        self._install_endpoint_fastpath()
        self._sessions: dict[str, _Session] = {}
        try:
            self._service_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._service_loop = None
        self._init_session_locks()
        self._http_client: Optional[Any] = None
        self._direct_execd_unreachable: bool = False

        self._pool = SandboxPool(
            jupyter_min_idle=0,
            jupyter_max_idle=s.opensandbox_pool_jupyter_max_idle,
            jupyter_factory=self._create_jupyter_sandbox,
            destroy_fn=self._destroy_sandbox,
            liveness_fn=self._probe_pooled_sandbox_alive,
            owner_fn=self._pooled_sandbox_owner,
        )
        self._jupyter_user_pool = _JupyterUserPool(
            factory=lambda uid: self._create_jupyter_sandbox(user_id=uid),
            destroy_fn=self._destroy_sandbox,
            liveness_fn=self._probe_pooled_sandbox_alive,
            owner_fn=self._pooled_sandbox_owner,
            max_idle_per_user=max(1, s.opensandbox_pool_jupyter_max_idle),
            max_in_flight_per_user=max(1, s.opensandbox_pool_max_total),
        )
        self._snapshot_idle_task: Optional[asyncio.Task] = None
        self._snapshot_gc_task: Optional[asyncio.Task] = None
        self._snapshot_workers_shutdown: asyncio.Event = asyncio.Event()

    @_on_service_loop
    async def start_process(self, req: ProcessRequest, yield_time_ms: int = 60000) -> dict:
        from core.sandbox.processes.cloud import process_service

        return await process_service(self).start(req, yield_time_ms)

    write_stdin = _on_service_loop(CloudSandboxMixin.write_stdin)

    async def current_sandbox_id(self, session_id: Optional[str]) -> Optional[str]:
        return await session_registry.lookup(session_id) if session_id else None

    @_on_service_loop
    async def touch_session(self, session_id: str) -> bool:
        return await super().touch_session(session_id)

    @_on_service_loop
    async def close_session(self, session_id: Optional[str]) -> None:
        """Explicitly destroy a persistent-session sandbox without raising on failure."""
        processes = getattr(self, "_command_processes", None)
        if processes:
            await processes.close_owner(session_id)
        if not session_id:
            return
        lock = await self._get_session_lock(session_id)
        async with lock, session_registry.claim(session_id):
            sess = self._sessions.get(session_id)
            bound = await session_registry.lookup(session_id)
            if sess is not None and str(sess.sandbox.id) != bound:
                await self._release_session(session_id, sess, detach_only=True)
                sess = None
            if sess is None and bound:
                sess = await self._attach_session(bound, user_id=None)
                if sess is not None:
                    self._sessions[session_id] = sess
            if sess is None:
                return
            try:
                await self._destroy_session(session_id, sess, reuse_sandbox=False)
            except Exception as exc:
                logger.warning("[opensandbox] close_session failed sid=%s: %s", session_id, exc)

    @_on_service_loop
    async def put_file(
        self, session_id: Optional[str], path: str, content: bytes, user_id: Optional[str] = None,
    ) -> None:
        if not session_id:
            raise SandboxError("sandbox put_file 需要 session_id（持久会话）；当前请求未绑定会话")
        async with self._session_use(session_id, user_id) as sess:
            try:
                layout = self._workspace_layout(getattr(sess, "user_id", None) or user_id)
                await write_file(sess.sandbox, path, content, layout)
            except Exception as e:  # noqa: BLE001
                raise SandboxError(f"write_file {path} 失败: {e}") from e
            from core.files.spaces.transport import get_space_transport

            await get_space_transport().after_use(sess.sandbox, getattr(sess, "user_id", None), path=path)

    @_on_service_loop
    async def get_file(
        self, session_id: Optional[str], path: str, user_id: Optional[str] = None,
    ) -> bytes:
        if not session_id:
            raise SandboxError("sandbox get_file 需要 session_id（持久会话）；当前请求未绑定会话")
        async with self._session_use(session_id, user_id) as sess:
            from core.files.spaces.transport import get_space_transport

            await get_space_transport().before_use(sess.sandbox, getattr(sess, "user_id", None), path=path)
            try:
                raw = await sess.sandbox.files.read_bytes(path)
            except Exception as e:  # noqa: BLE001
                raise SandboxError(f"read_bytes {path} 失败: {e}") from e
            return raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)

    @_on_service_loop
    async def get_file_to_path(
        self,
        session_id: Optional[str],
        path: str,
        destination: Path,
        *,
        max_bytes: int,
        user_id: Optional[str] = None,
    ) -> int:
        """Stream an OpenSandbox file into a backend-local path."""
        if not session_id:
            raise SandboxError("sandbox get_file 需要 session_id（持久会话）；当前请求未绑定会话")
        async with self._session_use(session_id, user_id) as sess:
            from core.files.spaces.transport import get_space_transport

            await get_space_transport().before_use(sess.sandbox, getattr(sess, "user_id", None), path=path)
            try:
                info_by_path = await sess.sandbox.files.get_file_info([path])
                info = info_by_path.get(path) if isinstance(info_by_path, dict) else None
                known_size = int(getattr(info, "size", 0) or 0)
                if known_size > max_bytes:
                    raise SandboxFileTooLargeError(actual_size=known_size, max_size=max_bytes)

                chunks = await sess.sandbox.files.read_bytes_stream(path, chunk_size=1024 * 1024)
                try:
                    return await stream_to_file(chunks, destination, max_bytes=max_bytes)
                finally:
                    close = getattr(chunks, "aclose", None)
                    if close is not None:
                        await close()
            except SandboxFileTooLargeError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise SandboxError(f"stream_file {path} 失败: {exc}") from exc

    @_on_service_loop
    async def health(self) -> bool:
        try:
            resp = await self._get_http_client().get(f"{self._domain.rstrip('/')}/health", timeout=3)
            return resp.status_code == 200
        except Exception:
            return False

    def bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._service_loop is not None and self._service_loop is not loop:
            raise RuntimeError("Sandbox provider already belongs to another event loop")
        self._service_loop = loop

    async def warmup(self) -> None:
        """Adopt owned instances and start pool/snapshot maintenance."""
        self.bind_loop()
        try:
            await self._adopt_existing_sandboxes()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[opensandbox] adopt existing sandboxes failed (continuing with fresh warmup): %s", exc)
        await self._pool.warmup()
        if settings.sandbox.opensandbox_snapshot_enabled:
            if self._snapshot_idle_task is None or self._snapshot_idle_task.done():
                self._snapshot_workers_shutdown.clear()
                self._snapshot_idle_task = asyncio.create_task(self._snapshot_idle_sessions_loop())
            if self._snapshot_gc_task is None or self._snapshot_gc_task.done():
                self._snapshot_gc_task = asyncio.create_task(self._snapshot_gc_loop())

    async def stop_maintenance(self) -> None:
        self._snapshot_workers_shutdown.set()
        for task in (self._snapshot_idle_task, self._snapshot_gc_task):
            if task is None or task.done():
                continue
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._snapshot_idle_task = self._snapshot_gc_task = None

    async def shutdown(self) -> None:
        """Gracefully detach sessions, close pools and stop snapshot workers."""
        processes = getattr(self, "_command_processes", None)
        if processes:
            await processes.close_all()
        await self.stop_maintenance()
        for sid, sess in list(self._sessions.items()):
            try:
                await self._release_session(sid, sess, detach_only=True)
            except Exception as e:  # noqa: BLE001
                logger.warning("[opensandbox] cleanup session=%s failed: %s", sid, e)
        self._sessions.clear()
        await self._pool.shutdown()
        await self._jupyter_user_pool.shutdown()
        if self._http_client is not None:
            try:
                await self._http_client.aclose()
            finally:
                self._http_client = None

    def _session_expiry_s(self) -> int:
        if not getattr(self, "_snapshot_expiry_enabled", False):
            return self._ttl_s
        capacity = max(self._snapshot_capacity, len(self._sessions) + 1)
        return self._ttl_s + capacity * self._SNAPSHOT_IDLE_LOOP_INTERVAL_S + self._snapshot_expiry_grace_s
