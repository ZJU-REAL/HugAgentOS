"""Runner HTTP endpoints for resumable, non-PTY commands."""

import codecs
import json
import os
import signal
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.workspace.sandbox.path_rules import paths
from core.workspace.sandbox.processes.sessions import ProcessSessionError, ProcessSessions
from fastapi import HTTPException
from pydantic import BaseModel

from .desktop_workspace import execution_directory
from .native_group import NativeGroupProcess
from .process_runtime import terminate_process_group

_SCRIPT_SUFFIXES = {"bash": ".sh", "python": ".py", "javascript": ".js"}


class SandboxLaunch(BaseModel):
    """Wire form of ``core.workspace.sandbox.oslayer.SandboxLaunch``.

    Declared here rather than imported so the sidecar stays a standalone service
    without backend business dependencies — the Docker image ships only the
    runner package and shared process-lifecycle modules. The two definitions are joined by the JSON on the wire, and the
    backend's own test suite asserts they agree.

    ``spawn_plan`` is the form Windows uses: its confinement lives in an access
    token that has to be attached while the process is created, so there is no
    command that could wrap another command into it.
    """

    backend: str = ""
    argv_prefix: List[str] = []
    env: Dict[str, str] = {}
    spawn_plan: Optional[Dict[str, Any]] = None


class ProcessRequest(BaseModel):
    """A command to start in one conversation's workspace."""

    script_content: str
    script_name: str
    language: str = "python"
    params: Dict[str, Any] = {}
    timeout: int | None = None
    resource_files: Optional[Dict[str, str]] = None
    input_files: Optional[Dict[str, str]] = None
    input_files_b64: Optional[Dict[str, str]] = None
    session_id: str
    user_id: Optional[str] = None
    capability_view_key: Optional[str] = None
    # OS-level confinement for this execution, decided by the backend's
    # permission layer: an argv prefix to put in front of the interpreter and an
    # environment overlay. The sidecar applies both verbatim and never decides
    # whether an execution should be confined — that call belongs to whoever
    # knows the user's permission preset.
    sandbox_launch: Optional[SandboxLaunch] = None
    yield_time_ms: int = 60000
    yield_on_output: bool = False
    capability_run_id: Optional[str] = None
    capability_scope: str = ""
    cwd: Optional[str] = None


class WriteRequest(BaseModel):
    sandbox_session_id: str
    user_id: Optional[str] = None
    session_id: str
    chars: str = ""
    yield_time_ms: int = 60000


class DeadlineRequest(BaseModel):
    sandbox_session_id: str
    user_id: str
    session_id: str
    binding: str
    expires_at: float
    absolute_deadline: Optional[float] = None


@dataclass
class _Command:
    """A checked request: what to run, where, and what it reads on standard input."""

    request: ProcessRequest
    workspace: Path
    cwd: Path
    script: str
    args: list[str]
    params: dict


class ProcessApi:
    """The command endpoints, on top of the server's workspace rules and environment."""

    def __init__(self, server) -> None:
        self.server = server
        self.sessions = ProcessSessions()

    def _checked(self, req: ProcessRequest) -> _Command:
        server = self.server
        if req.language not in server.INTERPRETERS:
            raise HTTPException(400, f"Unsupported language: {req.language}")
        if len(req.script_content) > server.MAX_SCRIPT_SIZE:
            raise HTTPException(400, "Command is too large")
        workspace = server._session_workspace(
            req.session_id,
            create=True,
            user_id=req.user_id,
            capability_view_key=req.capability_view_key,
        )
        cwd = workspace
        if req.cwd is not None:
            if not server._is_local():
                raise HTTPException(400, "Explicit cwd is supported only by the local runner")
            cwd = execution_directory(req.cwd)

        def text(value: str) -> str:
            return server._workspace_rules().execution_text(
                value, req.language, workspace, req.user_id
            )

        script = text(req.script_content)
        for name in (
            req.script_name,
            *(req.resource_files or {}),
            *(req.input_files or {}),
            *(req.input_files_b64 or {}),
        ):
            server._validate_filename(name)
        server._seed_files(req)
        params = dict(req.params)
        raw_args = params.pop("_args", [])
        args = [text(str(arg)) for arg in raw_args] if isinstance(raw_args, list) else []
        return _Command(req, workspace, cwd, script, args, params)

    async def _spawn(self, command: _Command) -> "LocalHandle":
        server, req = self.server, command.request
        directory = Path(tempfile.mkdtemp(prefix=".__process_", dir=command.workspace))
        fd, name = tempfile.mkstemp(
            prefix=".__process_script_",
            suffix=_SCRIPT_SUFFIXES[req.language],
            dir=server._workspace_rules().script_directory(
                command.workspace, paths.WORKSPACE, req.language
            ),
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(command.script)
        handle = LocalHandle(directory, Path(name), _capability(req))
        if req.params or req.language != "bash":
            handle.send_input(directory / "stdin.json", command.params)
        native = req.session_id.startswith("workbench-") and sys.platform.startswith("linux")
        try:
            handle.proc = await server._spawn_subprocess(
                [*server.INTERPRETERS[req.language], name, *command.args],
                str(command.cwd),
                req.sandbox_launch,
                (handle.stdin, handle.stdout, handle.stderr),
                **({"native_group": True} if native else {}),
            )
            return handle
        except BaseException:
            await handle.close()
            raise

    async def start(self, req: ProcessRequest):
        command = self._checked(req)
        try:
            return await self.sessions.start(
                lambda: self._spawn(command),
                (req.session_id, req.user_id or ""),
                max(250, min(req.yield_time_ms, 60000)),
                req.timeout,
                yield_on_output=req.yield_on_output,
            )
        except ProcessSessionError as exc:
            raise HTTPException(400, str(exc)) from exc

    async def set_deadline(self, req: DeadlineRequest):
        try:
            armed = self.sessions.set_deadline(
                req.session_id,
                (req.sandbox_session_id, req.user_id),
                req.binding,
                req.expires_at,
                req.absolute_deadline,
            )
            return {"armed": armed, "supported": armed}
        except ProcessSessionError as exc:
            raise HTTPException(400, str(exc)) from exc

    async def write(self, req: WriteRequest):
        try:
            return await self.sessions.write(
                req.session_id,
                (req.sandbox_session_id, req.user_id or ""),
                req.chars,
                req.yield_time_ms,
            )
        except ProcessSessionError as exc:
            raise HTTPException(400, str(exc)) from exc


def _capability(req: ProcessRequest) -> dict:
    """What the backend checks again before it trusts this command's output."""
    if not req.capability_run_id:
        return {}
    return {
        "_capability": {
            "run_id": req.capability_run_id,
            "scope": req.capability_scope,
            "user_id": req.user_id,
        }
    }


def install(server) -> ProcessSessions:
    """Serve the command endpoints on ``server.app``; returns the running commands."""
    api = ProcessApi(server)
    server.app.post("/processes/start")(api.start)
    server.app.post("/processes/deadline")(api.set_deadline)
    server.app.post("/processes/write")(api.write)
    server.app.on_event("shutdown")(api.sessions.close_all)
    return api.sessions


class LocalHandle:
    def __init__(self, directory, script=None, metadata=None):
        self.script = script
        self.metadata = metadata or {}
        self.proc = None
        self.started = time.monotonic()
        self.behind = False
        self.stdin = open(os.devnull, "rb")
        self.stdout = (directory / "stdout.log").open("wb")
        self.stderr = (directory / "stderr.log").open("wb")
        self.readers = [(directory / name).open("rb") for name in ("stdout.log", "stderr.log")]
        self.decoders = [codecs.getincrementaldecoder("utf-8")("replace") for _ in range(2)]
        self.log_paths = {name: str(directory / (name + ".log")) for name in ("stdout", "stderr")}

    def send_input(self, path: Path, params: dict) -> None:
        """Give the command its parameters as JSON on standard input."""
        self.stdin.close()
        path.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
        self.stdin = path.open("rb")
        if os.name != "nt":
            # Parameters carry plugin worker tokens; the open file is enough.
            path.unlink()

    async def poll(self):
        chunks = []
        for reader, decoder in zip(self.readers, self.decoders):
            if os.fstat(reader.fileno()).st_size > 64 * 1024 * 1024:
                raise ValueError("Command log exceeded 64 MiB; command stopped")
            chunks.append(decoder.decode(reader.read(262144)))
        code = self.proc.returncode
        # Drain remaining output before declaring completion.
        self.behind = any(r.tell() < os.fstat(r.fileno()).st_size for r in self.readers)
        if self.behind:
            code = None
        if code is not None:
            chunks = [
                text + decoder.decode(b"", final=True)
                for text, decoder in zip(chunks, self.decoders)
            ]
        return chunks[0], chunks[1], code

    def next_poll_delay(self):
        """Notice a short command's exit at once and stay idle beside a long one."""
        if self.behind:
            return 0
        return min(0.1, max(0.005, (time.monotonic() - self.started) / 8))

    async def interrupt(self):
        if self.proc is None or self.proc.returncode is not None:
            return
        if hasattr(self.proc, "signal_group"):
            self.proc.signal_group(signal.SIGINT)
            return
        if os.name == "nt":
            # Headless Windows children have no console for CTRL_C_EVENT.
            await terminate_process_group(self.proc)
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass

    def prepare_deadline(self):
        if not isinstance(self.proc, NativeGroupProcess) or not self.proc.pin_namespace():
            return None  # No verified kernel group lifecycle on this platform.
        return self.proc.kill

    def deadline_stopped(self):
        return hasattr(self.proc, "group_stopped") and self.proc.group_stopped()

    async def close(self):
        await terminate_process_group(self.proc)
        close = getattr(self.proc, "close", None)
        if close:
            close()
        for stream in (self.stdin, self.stdout, self.stderr, *self.readers):
            stream.close()
        if self.script:
            self.script.unlink(missing_ok=True)
