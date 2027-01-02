"""Persistent OpenSandbox sessions: construction, file access and worker lifecycle."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, Optional

import core.workspace.sandbox.sessions.registry as session_registry
from core.foundation.config.settings import settings
from core.workspace.sandbox.errors import SandboxError, SandboxFileTooLargeError
from core.workspace.sandbox.processes.dispatch import on_service_loop
from core.workspace.sandbox.providers.base import CloudProvider, SessionLockMixin, stream_to_file
from core.workspace.sandbox.providers.opensandbox.admin import AdminMixin
from core.workspace.sandbox.providers.opensandbox.capacity.user_pool import JupyterUserPool
from core.workspace.sandbox.providers.opensandbox.commands import CommandsMixin
from core.workspace.sandbox.providers.opensandbox.connection import Controller
from core.workspace.sandbox.providers.opensandbox.execd import logger, write_files
from core.workspace.sandbox.providers.opensandbox.execution import ExecutionMixin
from core.workspace.sandbox.providers.opensandbox.instances.adoption import AdoptionMixin
from core.workspace.sandbox.providers.opensandbox.instances.creation import CreationMixin
from core.workspace.sandbox.providers.opensandbox.instances.lifecycle import LifecycleMixin
from core.workspace.sandbox.providers.opensandbox.instances.snapshots import SnapshotsMixin
from core.workspace.sandbox.providers.opensandbox.models import SandboxSessionRecord
from core.workspace.sandbox.spaces import transport as space_transport


class OpenSandboxProvider(
    CommandsMixin,
    CreationMixin,
    SnapshotsMixin,
    LifecycleMixin,
    ExecutionMixin,
    AdminMixin,
    AdoptionMixin,
    SessionLockMixin,
    CloudProvider,
):
    name = "opensandbox"
    mounts_file_spaces = True
    prewarms_resources = True

    def __init__(self) -> None:
        try:
            from opensandbox import Sandbox  # noqa: F401
        except ImportError as e:
            raise SandboxError(
                "未安装 opensandbox SDK，请在 requirements 中加入 'opensandbox>=0.1.15' 并重建镜像"
            ) from e

        s = settings.sandbox
        self._controller = Controller.configured()
        self._image = s.opensandbox_image
        self._ttl_s = s.idle_ttl_s
        self._snapshot_expiry_grace_s = 60 + s.opensandbox_request_timeout_s
        self._snapshot_expiry_enabled = s.opensandbox_snapshot_enabled
        self._snapshot_capacity = max(1, s.opensandbox_pool_max_total)
        self._ready_timeout_s = s.opensandbox_ready_timeout_s
        self._request_timeout_s = s.opensandbox_request_timeout_s
        self._renew_min_interval_s = 60

        self._sessions: dict[str, SandboxSessionRecord] = {}
        try:
            self._service_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._service_loop = None
        self._init_session_locks()
        self._direct_execd_unreachable: bool = False

        self._jupyter_user_pool = JupyterUserPool(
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

    async def current_sandbox_id(self, session_id: Optional[str]) -> Optional[str]:
        return await session_registry.lookup(session_id) if session_id else None

    @on_service_loop
    async def touch_session(self, session_id: str) -> bool:
        return await super().touch_session(session_id)

    @on_service_loop
    async def close_session(self, session_id: Optional[str]) -> None:
        """Explicitly destroy a persistent-session sandbox without raising on failure."""
        await self._close_commands(session_id)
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

    async def put_file(self, session_id, path, content: bytes, user_id=None) -> None:
        await self.put_files(session_id, {path: content}, user_id=user_id)

    @on_service_loop
    async def put_files(self, session_id, files, user_id=None) -> None:
        async with self._file_session(session_id, user_id, "put_file") as (sandbox, owner):
            try:
                await write_files(sandbox, files, self._workspace_layout(owner or user_id))
            except Exception as e:  # noqa: BLE001
                raise SandboxError(f"write_file {'、'.join(files)} 失败: {e}") from e
            for path in files:
                await space_transport.get_space_transport().after_use(sandbox, owner, path=path)

    @on_service_loop
    async def get_file(self, session_id, path, user_id=None) -> bytes:
        async with self._file_session(session_id, user_id, "get_file") as (sandbox, owner):
            await space_transport.get_space_transport().before_use(sandbox, owner, path=path)
            try:
                raw = await sandbox.files.read_bytes(path)
            except Exception as e:  # noqa: BLE001
                raise SandboxError(f"read_bytes {path} 失败: {e}") from e
            return raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)

    @on_service_loop
    async def get_file_to_path(
        self, session_id, path, destination, *, max_bytes: int, user_id=None
    ) -> int:
        """Stream an OpenSandbox file into a backend-local path."""
        async with self._file_session(session_id, user_id, "get_file") as (sandbox, owner):
            await space_transport.get_space_transport().before_use(sandbox, owner, path=path)
            try:
                info_by_path = await sandbox.files.get_file_info([path])
                info = info_by_path.get(path) if isinstance(info_by_path, dict) else None
                known_size = int(getattr(info, "size", 0) or 0)
                if known_size > max_bytes:
                    raise SandboxFileTooLargeError(actual_size=known_size, max_size=max_bytes)

                chunks = await sandbox.files.read_bytes_stream(path, chunk_size=1024 * 1024)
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

    @asynccontextmanager
    async def _file_session(self, session_id, user_id, operation: str):
        """The conversation's sandbox and the account it belongs to, for one file operation."""
        if not session_id:
            raise SandboxError(
                f"sandbox {operation} 需要 session_id（持久会话）；当前请求未绑定会话"
            )
        async with self._session_use(session_id, user_id) as sess:
            yield sess.sandbox, getattr(sess, "user_id", None)

    @on_service_loop
    async def health(self) -> bool:
        return await self._controller.health()

    def bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._service_loop is not None and self._service_loop is not loop:
            raise RuntimeError("Sandbox provider already belongs to another event loop")
        self._service_loop = loop

    async def warmup(self) -> None:
        """Adopt owned instances and start snapshot maintenance."""
        self.bind_loop()
        try:
            await self._adopt_existing_sandboxes()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[opensandbox] adopt existing sandboxes failed (continuing with fresh warmup): %s",
                exc,
            )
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
        """Detach sessions, close the user pool and stop snapshot workers."""
        await self._close_all_commands()
        await self.stop_maintenance()
        for sid, sess in list(self._sessions.items()):
            try:
                await self._release_session(sid, sess, detach_only=True)
            except Exception as e:  # noqa: BLE001
                logger.warning("[opensandbox] cleanup session=%s failed: %s", sid, e)
        self._sessions.clear()
        await self._jupyter_user_pool.shutdown()
        await self._controller.aclose()

    def _make_config(self) -> Any:
        return self._controller.config()

    def _session_expiry_s(self) -> int:
        if not getattr(self, "_snapshot_expiry_enabled", False):
            return self._ttl_s
        capacity = max(self._snapshot_capacity, len(self._sessions) + 1)
        return (
            self._ttl_s
            + capacity * self._SNAPSHOT_IDLE_LOOP_INTERVAL_S
            + self._snapshot_expiry_grace_s
        )
