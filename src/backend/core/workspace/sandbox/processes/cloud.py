"""Managed commands on a cloud sandbox, whichever service provides it.

A provider launches a command and answers with a handle; this module keeps the handles.
SDK command IDs never leave the provider: callers get owner-bound opaque IDs. All
operations are routed to the event loop that owns the provider.
"""

from __future__ import annotations

import asyncio
import json
import shlex
import time
import uuid

from core.foundation.harness import registry
from core.workspace.sandbox.credentials import credential_environment, firecrawl_environment
from core.workspace.sandbox.errors import SandboxError
from core.workspace.sandbox.path_rules import paths
from core.workspace.sandbox.processes.dispatch import run_on_loop
from core.workspace.sandbox.processes.sessions import ProcessSessionError, ProcessSessions

# No process outlives its command, officecli's resident included: write each edit to disk at once.
_COMMAND_ENVS = {"OFFICECLI_RESIDENT_FLUSH": "each"}

# Language -> (interpreter, script suffix).
_LANGUAGES = {
    "bash": ("bash", ".sh"),
    "python": ("python3 -u", ".py"),
    "javascript": ("node", ".js"),
}


def command_environment(session_id) -> dict[str, str]:
    """A module's dedicated sandbox never receives the platform's extra credentials."""
    if registry.sandbox_route(str(session_id or "")) is not None:
        return dict(_COMMAND_ENVS)
    return {**_COMMAND_ENVS, **credential_environment(), **firecrawl_environment()}


def command_line(req) -> str:
    """The shell command that writes the request's script into the workspace and runs it.

    The script sits alongside staged modules/resources, preserving __file__,
    require('./module') and argv conventions. Each launch owns one file.
    """
    if req.language not in _LANGUAGES:
        raise SandboxError(f"Unsupported language: {req.language}")
    interpreter, suffix = _LANGUAGES[req.language]
    script = shlex.quote(f"{paths.WORKSPACE}/.__process_script_{uuid.uuid4().hex}{suffix}")
    params = dict(req.params)
    raw_args = params.pop("_args", [])
    args = [str(arg) for arg in raw_args] if isinstance(raw_args, list) else []
    invocation = " ".join([interpreter, script, *map(shlex.quote, args)])
    if req.params or req.language != "bash":
        stdin = shlex.quote(json.dumps(params, ensure_ascii=False))
        invocation = f"printf %s {stdin} | {invocation}"
    else:
        invocation += " < /dev/null"
    cleanup = shlex.quote("rm -f -- " + script)
    wrapper = (
        f"trap {cleanup} EXIT; printf %s {shlex.quote(req.script_content)} > {script}"
        f" && {invocation}"
    )
    return "bash -c " + shlex.quote(wrapper)


class CloudProcesses:
    """The managed commands of one provider."""

    def __init__(self, provider):
        self.provider = provider
        self.sessions = ProcessSessions()
        self.loop = asyncio.get_running_loop()

    async def _dispatch(self, action):
        if self.loop is not asyncio.get_running_loop() and self.loop.is_closed():
            raise SandboxError("Process service stopped; old process sessions cannot be resumed")
        return await run_on_loop(self.loop, action)

    async def start(self, req, yield_time_ms=60000):
        async def run():
            try:
                return await self.sessions.start(
                    lambda: self.provider.launch_command(req),
                    (req.session_id or "", req.user_id or ""),
                    max(250, min(yield_time_ms, 60000)),
                    req.timeout,
                    yield_on_output=req.yield_on_output,
                )
            except ProcessSessionError as exc:
                raise SandboxError(str(exc)) from exc
            except Exception as exc:
                raise SandboxError(
                    f"Command start failed; do not automatically rerun if launch state is uncertain: {exc}"
                ) from exc

        return await self._dispatch(run)

    async def write(
        self, session_id, *, sandbox_session_id, user_id=None, chars="", yield_time_ms=60000
    ):
        async def run():
            try:
                return await self.sessions.write(
                    session_id,
                    (sandbox_session_id, user_id or ""),
                    chars,
                    yield_time_ms,
                )
            except ProcessSessionError as exc:
                raise SandboxError(str(exc)) from exc

        return await self._dispatch(run)

    async def close_owner(self, session_id):
        return await self._dispatch(lambda: self.sessions.close_owner(session_id))

    async def close_all(self):
        return await self._dispatch(self.sessions.close_all)


class CloudHandle:
    """One running cloud command; providers add ``poll``, ``interrupt`` and ``close``."""

    # Most commands finish within tens of milliseconds, so a fixed interval made
    # every result wait for the next tick. Poll fast first and back off to the
    # steady interval; a long run costs a handful of extra status reads.
    poll_interval = 0.5
    first_poll_interval = 0.02

    def __init__(self, provider, req):
        self.provider = provider
        self.req = req
        self._poll_delay = self.first_poll_interval
        self.last_touch = 0.0
        self.metadata = {}
        self.finished = False

    def next_poll_delay(self):
        delay = self._poll_delay
        self._poll_delay = min(delay * 2, self.poll_interval)
        return delay

    async def touch(self):
        """Keep the conversation's sandbox alive while its command runs."""
        now = time.monotonic()
        if now - self.last_touch >= 30:
            if not await self.provider.touch_session(self.req.session_id):
                self.session_missing()
            self.last_touch = now

    def session_missing(self):
        """The provider no longer knows the conversation; a command may outlive that."""
