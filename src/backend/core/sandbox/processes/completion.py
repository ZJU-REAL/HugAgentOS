"""Completion client for internal jobs using the managed process protocol.

Unlike model tools, internal jobs need a final result. They consume successive
increments from the same process; a transport failure never starts another one.
"""

from __future__ import annotations

import asyncio

from core.sandbox.errors import SandboxError
from core.sandbox.protocol import ProcessRequest, ProcessResult

MAX_CAPTURE_CHARS = 1024 * 1024


def interrupt_process(provider, process_id: str, *, session_id: str, user_id: str):
    """Send Ctrl-C to one managed process; awaiting the call returns its latest result."""
    return provider.write_stdin(
        process_id,
        sandbox_session_id=session_id,
        user_id=user_id,
        chars="\x03",
        yield_time_ms=1000,
    )


class CompletionMixin:
    """Final-result API shared by sandbox providers for internal business jobs."""

    async def run_to_completion(self, request: ProcessRequest) -> ProcessResult:
        """Await one managed process, with bounded capture and explicit truncation."""
        start = asyncio.create_task(self.start_process(request, yield_time_ms=10000))
        try:
            result = await asyncio.shield(start)
        except asyncio.CancelledError:
            # A cancelled waiter does not cancel the launch. Harvest its handle
            # and interrupt that process only, without retrying or closing the chat.
            async def stop_after_start():
                try:
                    launched = await start
                    if launched.get("session_id"):
                        await interrupt_process(
                            self, launched["session_id"], session_id=request.session_id, user_id=request.user_id
                        )
                except Exception as fallback_error:
                    from core.infra.failures import record_best_effort_failure
                    record_best_effort_failure('core.sandbox.processes.completion:stop_after_start', fallback_error)

            await asyncio.shield(asyncio.create_task(stop_after_start()))
            raise
        captured = {"stdout": "", "stderr": ""}
        omitted = 0
        session_id = result.get("session_id")
        try:
            while True:
                for stream in captured:
                    value = captured[stream] + (result.get(stream) or "")
                    omitted += max(0, len(value) - MAX_CAPTURE_CHARS)
                    captured[stream] = value[-MAX_CAPTURE_CHARS:]
                omitted += result.get("output_omitted_chars", 0)
                if result.get("error"):
                    raise SandboxError(result["error"])
                if result.get("status") == "exited":
                    if result.get("exit_code") is None:
                        raise SandboxError("Process ended without an exit code")
                    if omitted:
                        raise SandboxError(
                            f"Process output exceeded capture limit ({omitted} characters omitted)"
                        )
                    return ProcessResult(
                        **captured,
                        exit_code=result["exit_code"],
                        execution_time_ms=result.get("execution_time_ms", 0),
                    )
                session_id = result.get("session_id")
                if result.get("status") != "running" or not session_id:
                    raise SandboxError("Invalid managed process response")
                result = await self.write_stdin(
                    session_id,
                    sandbox_session_id=request.session_id,
                    user_id=request.user_id,
                    yield_time_ms=60000,
                )
        except BaseException:
            if session_id:
                try:
                    await asyncio.shield(interrupt_process(
                        self, session_id, session_id=request.session_id, user_id=request.user_id
                    ))
                except Exception as fallback_error:
                    from core.infra.failures import record_best_effort_failure
                    record_best_effort_failure('core.sandbox.processes.completion:run_to_completion', fallback_error)
            raise
