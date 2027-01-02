"""What sandbox providers share: contract defaults, managed commands, session locks, bounded downloads."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterable
from pathlib import Path
from typing import Mapping, Optional
from weakref import WeakValueDictionary

from core.workspace.sandbox.errors import SandboxError, SandboxFileTooLargeError
from core.workspace.sandbox.processes.cloud import CloudProcesses
from core.workspace.sandbox.processes.completion import CompletionMixin
from core.workspace.sandbox.protocol import ProcessRequest


class ProviderDefaults(CompletionMixin):
    """The parts of the contract a provider answers this way unless it can do better."""

    mounts_file_spaces = False
    prewarms_resources = False

    async def put_files(
        self, session_id: Optional[str], files: Mapping[str, bytes], user_id: Optional[str] = None
    ) -> None:
        for path, content in files.items():
            await self.put_file(session_id, path, content, user_id=user_id)

    async def service_endpoint(self, session_id, user_id, port: int) -> tuple[str, dict]:
        raise ValueError("interactive_runtime_not_supported")

    async def execution_reference(self, process_id, req: ProcessRequest) -> Optional[dict]:
        return None

    async def recover_execution(self, reference: dict, req: ProcessRequest) -> dict:
        raise SandboxError("This provider cannot reconcile a command after service restart")

    async def release_execution(self, process_id, req: ProcessRequest) -> None:
        """No worker but this one can observe the command, so there is nothing to hand off."""


class CloudProvider(ProviderDefaults):
    """A remote sandbox service whose commands the backend observes through its SDK.

    ``launch_command(req)`` starts one command and returns its ``CloudHandle``.
    """

    runs_on_host = False
    _service_loop = None
    _processes: Optional[CloudProcesses] = None

    @property
    def processes(self) -> CloudProcesses:
        """The provider's managed commands, created on the loop of the first one."""
        if self._processes is None:
            self._processes = CloudProcesses(self)
        return self._processes

    async def start_process(self, req: ProcessRequest, yield_time_ms: int = 60000) -> dict:
        return await self.processes.start(req, yield_time_ms)

    async def write_stdin(self, session_id: str, **options) -> dict:
        return await self.processes.write(session_id, **options)

    async def _close_commands(self, session_id: Optional[str]) -> None:
        if self._processes is not None:
            await self._processes.close_owner(session_id)

    async def _close_all_commands(self) -> None:
        if self._processes is not None:
            await self._processes.close_all()


class SessionLockMixin:
    """Hand out one ``asyncio.Lock`` per session **per event loop**.

    Providers are process-wide singletons, but worker threads, scripts and tests may call
    them from loops of their own, and an ``asyncio.Lock`` raises on any loop but the first
    that awaited it. Entries are weak, so unused locks disappear. The registry lock only
    guards the dict (no ``await`` inside); it must be a thread lock to work across loops.
    """

    def _init_session_locks(self) -> None:
        self._session_locks: WeakValueDictionary[tuple[int, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._registry_lock = threading.Lock()

    async def _get_session_lock(self, session_id: str) -> asyncio.Lock:
        key = (id(asyncio.get_running_loop()), session_id)
        with self._registry_lock:
            lock = self._session_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._session_locks[key] = lock
            return lock


async def stream_to_file(chunks: AsyncIterable[bytes], destination: Path, *, max_bytes: int) -> int:
    """Write an async byte stream to ``destination`` with a hard byte limit.

    The partial destination is removed on any failure, including a stream that
    grows beyond ``max_bytes`` after its initial metadata check.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with destination.open("wb") as output:
            async for chunk in chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise SandboxFileTooLargeError(actual_size=total, max_size=max_bytes)
                output.write(chunk)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return total
