"""Commands inside an OpenSandbox instance: launch, observe, hand over, and reach their ports."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from urllib.parse import urlsplit

from core.workspace.sandbox.constants import EXECD_TOKEN_HEADER, SANDBOX_HOME
from core.workspace.sandbox.errors import SandboxError
from core.workspace.sandbox.ownership import as_user
from core.workspace.sandbox.path_rules import paths
from core.workspace.sandbox.processes.cloud import CloudHandle, command_environment, command_line
from core.workspace.sandbox.processes.dispatch import on_service_loop, run_on_loop
from core.workspace.sandbox.providers.base import CloudProvider
from core.workspace.sandbox.spaces import transport as space_transport

# execd does not source /opt/opensandbox/code-interpreter-env.sh, so its PATH would resolve
# python to the system one without pandas/docx etc. This PATH matches where
# Dockerfile.opensandbox installs packages (PY_BIN=3.14.2) and the node/go/java toolchains.
_IMAGE_ENVS: dict[str, str] = {
    "PATH": (
        "/opt/python/current/bin:"
        "/opt/node/v22.2.0/bin:"
        "/opt/go/1.25.5/bin:"
        "/usr/lib/jvm/java-21-openjdk-amd64/bin:"
        "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    ),
    "HOME": SANDBOX_HOME,
    "USER": "ubuntu",
    "LOGNAME": "ubuntu",
    "JAVA_HOME": "/usr/lib/jvm/java-21-openjdk-amd64",
    "NODE_PATH": "/opt/node/v22.2.0/lib/node_modules",
    "PLAYWRIGHT_BROWSERS_PATH": "/ms-playwright",
}


class OpenSandboxHandle(CloudHandle):
    # execd before v1.0.22 answers a background run before it registers the command,
    # so a status read right after launch can get "command not found" for a command
    # that is already running. Read that as "not started yet" for a short window
    # after our own launch; a recovered handle (no launched_at) gets no such window.
    registration_window_s = 2.0

    def __init__(
        self, provider, req, commands, execution_id, *, launched_at=None, sandbox=None, cursor=0
    ):
        super().__init__(provider, req)
        self.commands = commands
        self.execution_id = execution_id
        self.launched_at = launched_at
        self.cursor = self.metadata["execution_cursor"] = cursor
        self.detached = False
        # Present for commands launched here; a space copy is then stored before the exit.
        self.sandbox = sandbox
        self._exit_code = None
        self._writeback = None

    async def poll(self):
        # A synchronized space copy is stored before the exit is reported, so the
        # next command (and the user) sees what this one wrote. The upload runs
        # as a task: each poll stays short under the session's status timeout.
        if self._writeback is not None:
            if not self._writeback.done():
                return "", "", None
            self.finished = True
            report = self._writeback.result()
            text = report.text() if report else ""
            return ("\n" + text + "\n" if text else ""), "", self._exit_code
        out, err, code = await self._poll_command()
        if code is None or self.sandbox is None or not self.req.user_id:
            return out, err, code
        transport = space_transport.get_space_transport()
        if not transport.synchronizes:
            return out, err, code
        self._exit_code = code
        self._writeback = asyncio.create_task(transport.after_use(self.sandbox, self.req.user_id))
        return out, err, None

    async def _poll_command(self):
        await self.touch()
        # Read status before logs: when exit is observed, the subsequent log
        # read includes the final chunk rather than dropping it in a race.
        try:
            status = await self.commands.get_command_status(self.execution_id)
        except Exception as exc:
            if self._not_registered_yet(exc):
                return "", "", None
            raise
        logs = await self.commands.get_background_command_logs(
            self.execution_id, cursor=self.cursor
        )
        if logs.cursor is None:
            raise SandboxError(
                "Background log API returned no cursor; cannot safely read incremental output"
            )
        self.cursor = self.metadata["execution_cursor"] = logs.cursor
        if status.error and status.exit_code is None:
            raise SandboxError(status.error)
        code = None
        if status.running is False:
            if status.exit_code is None:
                raise SandboxError("Command ended without an exit code")
            code = status.exit_code
            self.finished = True
        # OpenSandbox's background API merges stdout/stderr.
        return logs.content or "", status.error or "", code

    def session_missing(self):
        raise SandboxError(
            "Original sandbox binding retired; refusing to use an old command handle"
        )

    def _not_registered_yet(self, exc):
        return (
            self.launched_at is not None
            and time.monotonic() - self.launched_at < self.registration_window_s
            and "command not found" in str(exc)
        )

    async def interrupt(self):
        await self.commands.interrupt(self.execution_id)

    async def close(self):
        # After the exit only the write-back may still run; it must finish
        # rather than be cancelled with the handle.
        if not self.finished and not self.detached and self._writeback is None:
            await self.interrupt()


def _owner(req):
    return req.session_id, req.user_id


class CommandsMixin:
    start_process = on_service_loop(CloudProvider.start_process)
    write_stdin = on_service_loop(CloudProvider.write_stdin)

    async def launch_command(self, req) -> OpenSandboxHandle:
        command = command_line(req)
        async with self._session_use(req.session_id, req.user_id) as sess:
            # skip_health_check starts execd asynchronously. Readiness reads may retry;
            # staging and process launch must never be replayed after uncertain results.
            async with asyncio.timeout(self._ready_timeout_s):
                while not await sess.sandbox.is_healthy():
                    await asyncio.sleep(0.25)
            await self._sync_inputs(sess, req)
            opts = as_user(
                background=True,
                timeout=None if req.timeout is None else timedelta(seconds=req.timeout),
                working_directory=paths.WORKSPACE,
                envs={**_IMAGE_ENVS, **command_environment(req.session_id)},
            )
            # As a subreaper the command keeps everything it starts, however detached,
            # until it ends; whatever is left then reaches PID 1 and is killed there.
            execution = await sess.sandbox.commands.run(
                "sandbox-init --subreaper " + command, opts=opts
            )
            if not execution.id:
                raise SandboxError("Background command returned no execution ID")
            return OpenSandboxHandle(
                self,
                req,
                sess.sandbox.commands,
                execution.id,
                launched_at=time.monotonic(),
                sandbox=sess.sandbox,
            )

    async def _with_commands(self, action):
        """Like ``run_on_loop``, but never waits for a service loop that is not running."""
        loop = self._service_loop
        if loop is not None and loop is not asyncio.get_running_loop() and not loop.is_running():
            raise SandboxError("Sandbox service loop is not running")
        return await run_on_loop(loop, action)

    async def execution_reference(self, process_id, req):
        if not process_id:
            return None

        async def describe():
            entry = self.processes.sessions.entries.get(process_id)
            if entry is None or entry.owner != _owner(req):
                raise SandboxError("Cannot describe another owner's command")
            handle = entry.handle
            if handle is None:
                return None
            return {
                "provider": self.name,
                "execution_id": handle.execution_id,
                "cursor": handle.cursor,
                "sandbox_id": await self.current_sandbox_id(req.session_id),
                "session_id": req.session_id,
                "user_id": req.user_id,
            }

        return await self._with_commands(describe)

    async def recover_execution(self, reference, req):
        if reference.get("provider") != self.name:
            raise SandboxError("This provider cannot reconcile a command after service restart")
        if (reference.get("session_id"), reference.get("user_id")) != _owner(req):
            raise SandboxError("Execution reference owner mismatch")

        async def recover():
            if await self.current_sandbox_id(req.session_id) != reference.get("sandbox_id"):
                raise SandboxError(
                    "Original sandbox binding is unavailable; command state is unknown"
                )
            sess = await self._get_or_create_session(req.session_id, user_id=req.user_id)
            if str(sess.sandbox.id) != reference["sandbox_id"]:
                raise SandboxError("Sandbox was replaced; refusing to adopt an unrelated command")

            async def attach():
                return OpenSandboxHandle(
                    self,
                    req,
                    sess.sandbox.commands,
                    reference["execution_id"],
                    cursor=reference["cursor"],
                )

            return await self.processes.sessions.start(
                attach, _owner(req), yield_time_ms=250, timeout=req.timeout
            )

        return await self._with_commands(recover)

    async def release_execution(self, process_id, req):
        if not process_id:
            return

        async def release():
            entry = self.processes.sessions.entries.get(process_id)
            if entry is None or entry.owner != _owner(req):
                return
            if entry.handle is not None:
                # Service shutdown normally kills unfinished commands. A handed-off
                # command belongs to the new worker and must survive that cleanup.
                entry.handle.detached = True
            if entry.task and not entry.task.done():
                entry.task.cancel()
                await asyncio.gather(entry.task, return_exceptions=True)

        await self._with_commands(release)

    @on_service_loop
    async def service_endpoint(self, session_id, user_id, port):
        session = await self._get_or_create_session(session_id, user_id=user_id)
        target = await session.sandbox.get_endpoint(port)
        url = target.endpoint if "://" in target.endpoint else "http://" + target.endpoint
        headers = dict(getattr(target, "headers", {}) or {})
        connection = session.sandbox.connection_config
        # Older servers omit gateway authentication from endpoint metadata.
        # Forward it only to the configured control-plane origin.
        remote, control = urlsplit(url), urlsplit(connection.get_base_url())
        if (remote.scheme, remote.netloc) == (control.scheme, control.netloc):
            headers = {**connection.headers, **headers}
            # This port is served by code inside the sandbox, which must not learn execd's token.
            headers.pop(EXECD_TOKEN_HEADER, None)
            if connection.get_api_key():
                headers.setdefault("OPEN-SANDBOX-API-KEY", connection.get_api_key())
        return url, headers
