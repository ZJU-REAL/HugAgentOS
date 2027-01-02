"""Managed sandbox process and file contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Protocol

from core.workspace.sandbox.oslayer import SandboxLaunch


@dataclass
class ProcessRequest:
    """A script launched as a managed process in a conversation workspace."""

    script_content: str
    script_name: str
    language: str = "python"
    params: dict = field(default_factory=dict)
    timeout: Optional[int] = None
    resource_files: Optional[dict[str, str]] = None
    input_files: Optional[dict[str, str]] = None
    input_files_b64: Optional[dict[str, str]] = None
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    capability_run_id: Optional[str] = None
    capability_scope: str = ""
    sandbox_launch: Optional[SandboxLaunch] = None
    cwd: Optional[str] = None
    yield_on_output: bool = False


@dataclass
class ProcessResult:
    stdout: str
    stderr: str
    exit_code: int
    execution_time_ms: int


class SandboxAdminNotSupported(Exception):
    """Raised when the active provider does not support a read-only admin capability."""


@dataclass
class SandboxAdminCapabilities:
    provider: str
    can_list: bool = False
    can_inspect: bool = False
    can_pool_stats: bool = False
    can_snapshots: bool = False
    can_kill: bool = False


@dataclass
class SandboxInfo:
    sandbox_id: str
    session_id: Optional[str] = None
    user_id: Optional[str] = None
    pool_kind: Optional[str] = None
    state: str = "active"
    idle_seconds: Optional[float] = None
    owner_tag: Optional[str] = None
    backend_managed: bool = True
    ownership: Optional[str] = None
    extra: dict = field(default_factory=dict)


class SandboxProvider(Protocol):
    """Execution contract every sandbox provider satisfies (no defaults on data members).

    ``core.workspace.sandbox.providers.base`` holds the answers most providers share.
    """

    name: str
    # Commands run on this machine, without a container boundary.
    runs_on_host: bool
    # An account's cloud file spaces reach the sandbox.
    mounts_file_spaces: bool
    # The provider starts and stops a session's plugin workers itself.
    prewarms_resources: bool

    async def run_to_completion(self, req: ProcessRequest) -> ProcessResult: ...
    async def start_process(self, req: ProcessRequest, yield_time_ms: int = 60000) -> dict: ...

    async def write_stdin(
        self,
        session_id: str,
        *,
        sandbox_session_id: str,
        user_id: Optional[str] = None,
        chars: str = "",
        yield_time_ms: int = 60000,
    ) -> dict: ...

    async def execution_reference(self, process_id, req: ProcessRequest) -> Optional[dict]:
        """A durable reference to a running command, or None when it dies with this worker.

        References stay in the job and command tables and never enter model-facing tool
        responses. The row grants ownership; the provider separately checks user/session.
        """

    async def recover_execution(self, reference: dict, req: ProcessRequest) -> dict:
        """Observe the referenced command again, from any worker, without rerunning it."""

    async def release_execution(self, process_id, req: ProcessRequest) -> None:
        """Retire only this worker's poller after a lease moves to another worker."""

    async def service_endpoint(self, session_id, user_id, port: int) -> tuple[str, dict]:
        """URL and headers that reach ``port`` inside the conversation's sandbox."""

    async def put_file(
        self, session_id: Optional[str], path: str, content: bytes, user_id: Optional[str] = None,
    ) -> None: ...

    async def put_files(
        self, session_id: Optional[str], files: Mapping[str, bytes], user_id: Optional[str] = None
    ) -> None:
        """``put_file`` for several files, as one use of the sandbox where that is cheaper."""

    async def get_file(
        self, session_id: Optional[str], path: str, user_id: Optional[str] = None,
    ) -> bytes: ...

    async def get_file_to_path(
        self,
        session_id: Optional[str],
        path: str,
        destination: Path,
        *,
        max_bytes: int,
        user_id: Optional[str] = None,
    ) -> int: ...

    async def current_sandbox_id(self, session_id: Optional[str]) -> Optional[str]: ...
    async def close_session(self, session_id: Optional[str]) -> None: ...
    async def touch_session(self, session_id: str) -> bool: ...
    async def health(self) -> bool: ...


class SandboxAdmin(Protocol):
    """Read-only admin queries for the security console."""

    def admin_capabilities(self) -> "SandboxAdminCapabilities": ...
    async def admin_list_sandboxes(self) -> list["SandboxInfo"]: ...
    async def admin_get_sandbox(self, sandbox_id: str) -> Optional["SandboxInfo"]: ...
    def admin_pool_stats(self) -> dict: ...


class OrdinarySandboxProvider(SandboxProvider, SandboxAdmin, Protocol):
    """Execution plus admin contract for SANDBOX_PROVIDER implementations."""
