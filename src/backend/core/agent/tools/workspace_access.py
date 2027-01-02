"""One run's way to the files its native tools work on.

A file lives in the sandbox session, in a mounted space, or (desktop local mode) on the
host. :class:`WorkspaceAccess` says whose they are and hides where they are: tools resolve
the model's path once and read or write the physical one.
"""

from __future__ import annotations

import asyncio
import os
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Optional

from core.agent.tools.results import ToolFailure
from core.agent.tools.sandbox.session import resolve_sandbox_session, sandbox_exec_bash
from core.foundation.config import local_mode
from core.foundation.harness.registry.host_runtime import maybe_snapshot_local
from core.foundation.infra.failures import record_best_effort_failure
from core.workspace import sandbox
from core.workspace.projects.edition import ProjectScope
from core.workspace.projects.source import read_scope_access, scope_verdict
from core.workspace.sandbox import SandboxError
from core.workspace.sandbox.path_rules.resolution import (
    to_physical_path,
    validate_project_scope_path,
    validate_workspace_path,
)
from core.workspace.sandbox.permissions.tickets import (
    CURRENT_PERMISSION_TICKET,
    PermissionEnforcementError,
    require_local_path_permission,
)


def current_scope_error(
    scope: Any, actor: Optional[str], *, write: bool = False
) -> Optional[dict[str, Any]]:
    """The tool error for this call's project scope, or None.

    A governed tool runs under a permission ticket whose dispatch already
    checked the scope off the event loop, immediately before this call; the
    tool reads that verdict. Only a call without one checks the database here.
    """
    if not scope:
        return None
    ticket = CURRENT_PERMISSION_TICKET.get()
    verdict = ticket.project_scope if ticket is not None and ticket.active else None
    if verdict is None or not verdict.covers(scope, actor):
        verdict = scope_verdict(scope, actor, read_scope_access(scope, actor))
    return verdict.error(write=write)


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def _write_bytes(path: str, data: bytes) -> None:
    if parent := os.path.dirname(path):
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


@dataclass(frozen=True)
class WorkspaceAccess:
    """Who a run's tools act for, and in which sandbox session and project."""

    user_id: Optional[str] = None
    chat_id: Optional[str] = None
    sandbox_session_id: Optional[str] = None
    project_folder_name: Optional[str] = None
    scope: Optional[ProjectScope] = None

    @property
    def session(self) -> Optional[str]:
        return resolve_sandbox_session(self.sandbox_session_id, self.chat_id)

    async def _in_scope(self, path: Optional[str], write: bool) -> Optional[str]:
        """The physical path once the project scope allows the call.

        Without a project scope both answers are pure. With one, the scope verdict
        may need the database (a call without a permission ticket) and so may the
        path (a team project's folder), so both are resolved in one worker thread.
        """

        def resolve() -> tuple[Optional[dict[str, Any]], Optional[str]]:
            error = current_scope_error(self.scope, self.user_id, write=write)
            if error or path is None:
                return error, None
            located = to_physical_path(
                path, self.user_id, session_id=self.session, scope=self.scope
            )
            return None, located

        if not self.scope:
            return path and to_physical_path(path, self.user_id, session_id=self.session)
        error, physical = await asyncio.to_thread(resolve)
        if error:
            raise ToolFailure(**error)
        return physical

    async def require_scope(self) -> None:
        """Fail when the project scope refuses this call."""
        await self._in_scope(None, write=False)

    async def resolve(self, path: str, *, write: bool = False) -> str:
        """Validate the model's path and the project scope; the physical path to open."""
        path_error = validate_workspace_path(path) or validate_project_scope_path(
            path, self.project_folder_name
        )
        physical = await self._in_scope(None if path_error else path, write)
        if path_error:
            raise ToolFailure(path_error)
        return physical

    async def read(self, physical: str) -> bytes:
        if local_mode.local_mode_enabled():
            require_local_path_permission(physical, "read")
            return await asyncio.to_thread(_read_bytes, physical)
        provider = sandbox.get_sandbox_provider()
        return await provider.get_file(self.session, physical, user_id=self.user_id)

    async def write(self, physical: str, data: bytes, *, caller: str) -> None:
        """Snapshot (best effort, local mode) and write; ``caller`` names the tool in failure records."""
        try:
            await asyncio.to_thread(maybe_snapshot_local, physical)
        except Exception as error:
            record_best_effort_failure(caller, error)
        try:
            if local_mode.local_mode_enabled():
                require_local_path_permission(physical, "write")
                await asyncio.to_thread(_write_bytes, physical, data)
            else:
                provider = sandbox.get_sandbox_provider()
                await provider.put_file(self.session, physical, data, user_id=self.user_id)
        except PermissionEnforcementError as exc:
            raise ToolFailure(str(exc), blocked=True) from exc
        except (SandboxError, OSError) as exc:
            raise ToolFailure(f"写入失败: {exc}") from exc

    async def run_script(self, script: str, *, timeout: int) -> tuple[int, str, str]:
        return await sandbox_exec_bash(
            script, chat_id=self.session, user_id=self.user_id, timeout=timeout
        )


# Weak values: a lock disappears once no call holds or waits on it.
_mutation_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


@asynccontextmanager
async def file_mutation_lock(physical: str) -> AsyncIterator[None]:
    """Serialize Edit/Write calls that target the same file (pi-mono ``file-mutation-queue.ts``).

    Parallel tool calls on one file would otherwise read the same base content and the last
    write would silently drop the other changes. Different files still run in parallel.
    """
    lock = _mutation_locks.get(physical)
    if lock is None:
        lock = _mutation_locks[physical] = asyncio.Lock()
    async with lock:
        yield
