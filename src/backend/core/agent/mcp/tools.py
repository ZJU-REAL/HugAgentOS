"""AgentScope tool boundary over a live native MCP session."""

import hashlib
import json
import math

from agentscope.message import TextBlock
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase
from agentscope.tool._response import ToolChunk
from core.agent.mcp.callbacks import CURRENT_CALL
from core.agent.mcp.deadline import InvocationBudget
from core.agent.mcp.results import (
    describe_error,
    error_result,
    is_timeout,
    poisons_session,
    tool_result,
)
from core.foundation.harness.registry import client_sessions
from core.foundation.harness.registry.mcp_services import BackendCallError, backend_call
from core.foundation.harness.tool_call_context import CURRENT_TOOL_CALL_ID

MAX_QUEUED_PROGRESS = 32


def _call_key(name, arguments):
    body = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(f"{name}\0{body}".encode()).hexdigest()


def _annotations(descriptor):
    return descriptor.annotations.model_dump(mode="json") if descriptor.annotations else None


def queue_progress(queue, event):
    """Keep only the newest event per call; the stream loop drains the queue between events."""
    for index, queued in enumerate(queue):
        if queued["tool_id"] == event["tool_id"]:
            queue[index] = event
            return
    if len(queue) < MAX_QUEUED_PROGRESS:
        queue.append(event)


class SessionTool(ToolBase):
    """A run's tool over a session; the run handle decides whether it may still call."""

    is_mcp = True

    def __init__(self, resource, timeout):
        super().__init__()
        self.resource, self.mcp_name, self.timeout = resource, resource.name, timeout

    def _require_open(self):
        if self.resource.client_session_lease:
            client_sessions.require(*self.resource.client_session_lease)
        if self.resource.closed or self.resource.session.stopped:
            raise RuntimeError("MCP run lease is closed")

    def _unreachable(self, exc):
        # Nothing was sent: the deferred session never connected, so no outcome is unknown.
        return error_result(
            f"MCP 服务连接失败，本次调用未执行：{describe_error(exc)}"[:2000], server=self.mcp_name
        )

    def _superseded(self):
        """Refusal when this tool's live definition no longer matches the run's, else None."""
        return None

    async def _invoke(self, operation, *, exclusive, write_key=None):
        """Run one request; only a lost session is fatal, other failures become results."""
        resource, session = self.resource, self.resource.session
        if session.connect_error is not None:
            return self._unreachable(session.connect_error)
        self._require_open()
        if not session.ready:
            try:
                await session.connect()
            except Exception as exc:
                return self._unreachable(exc)
        if session.surface_changed and (refusal := self._superseded()) is not None:
            return refusal
        if write_key is not None and write_key in resource.unknown_outcomes:
            return error_result(
                "该写操作上次以相同参数调用时结果未知，已拒绝重复执行。请先核对服务端状态。",
                server=self.mcp_name,
                outcome_unknown=True,
            )
        async with session.calls.exclusive() if exclusive else session.calls.shared():
            self._require_open()
            call = resource.interactions.open_call(session) if resource.interactions else None
            token = CURRENT_CALL.set(call)
            if call is not None:
                session.in_flight.add(call)
            try:
                async with InvocationBudget(self.timeout) as budget:
                    if call is not None:
                        call.budget = budget
                    return await operation()
            except BaseException as exc:
                if poisons_session(exc):
                    session.failed = True
                    raise
                if write_key is not None and is_timeout(exc):
                    resource.unknown_outcomes.add(write_key)
                    return error_result(
                        f"MCP 写操作未在预期内完成（{type(exc).__name__}），结果未知。请核对服务端状态，不要直接重试。",
                        server=self.mcp_name,
                        outcome_unknown=True,
                    )
                return error_result(
                    f"MCP 调用失败：{type(exc).__name__}: {exc}"[:2000], server=self.mcp_name
                )
            finally:
                CURRENT_CALL.reset(token)
                if call is not None:
                    session.in_flight.discard(call)
                    await call.finish()


class RemoteTool(SessionTool):
    def __init__(self, resource, descriptor, timeout):
        super().__init__(resource, timeout)
        self.name = descriptor.name
        self.description = descriptor.description or descriptor.name
        self.input_schema = descriptor.input_schema
        self.is_read_only = bool(descriptor.annotations and descriptor.annotations.read_only_hint)
        # Read-only calls have no effects to order, so the agent may run them together.
        self.is_concurrency_safe = self.is_read_only
        self.descriptor = descriptor

    def _superseded(self):
        # The run was built on a cached listing that has since changed. A tool that is
        # gone, or whose annotations (the basis of its approval) changed, is refused for
        # this run; one whose description or schema changed still runs, and the server
        # validates the arguments. The next assembly sees the new listing.
        live = next(
            (d for d in self.resource.session.descriptors if d.name == self.descriptor.name), None
        )
        if live is None:
            return error_result(
                f"工具「{self.name}」已在服务端移除，本次调用未执行。", server=self.mcp_name
            )
        if _annotations(live) != _annotations(self.descriptor):
            return error_result(
                f"工具「{self.name}」的读写标注已在服务端变化，本次调用未执行；下一轮会按新定义重新审批。",
                server=self.mcp_name,
            )
        return None

    async def check_permissions(self, *_args, **_kwargs):
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW if self.is_read_only else PermissionBehavior.ASK,
            message="MCP operation is subject to the run execution policy",
        )

    async def _call_in_backend(self, handler, kwargs):
        self._require_open()
        try:
            result = await handler(
                self.name,
                kwargs,
                self.resource.session.cfg.get("headers") or {},
                self.resource.interactions,
            )
        except BackendCallError as exc:
            return error_result(str(exc), server=self.mcp_name)
        return ToolChunk(
            content=[TextBlock(text=json.dumps(result, ensure_ascii=False, default=str))]
        )

    async def call(self, **kwargs):
        if (handler := backend_call(kwargs, self.resource.session.cfg.get("url"))) is not None:
            return await self._call_in_backend(handler, kwargs)
        tool_call_id = CURRENT_TOOL_CALL_ID.get()
        interactions = self.resource.interactions

        async def progress(value, total, message):
            if interactions is None or interactions.agent is None:
                return
            queue_progress(
                interactions.agent.state.pending_mcp_progress,
                {
                    "tool_id": tool_call_id,
                    "name": self.name,
                    "server_id": self.mcp_name,
                    "progress": value,
                    "total": total,
                    "message": str(message or "")[:500],
                },
            )

        async def operation():
            result = await self.resource.session.client.call_tool(
                self.descriptor.name,
                kwargs,
                # The outer pausable budget owns execution time. A second SDK
                # wall clock would expire during legacy server-to-client elicitation.
                read_timeout_seconds=math.inf if interactions is not None else self.timeout,
                progress_callback=progress,
            )
            return tool_result(result)

        return await self._invoke(
            operation,
            exclusive=not self.is_read_only,
            write_key=None if self.is_read_only else _call_key(self.name, kwargs),
        )
