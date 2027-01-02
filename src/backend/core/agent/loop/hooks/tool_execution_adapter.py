"""SDK stream and payload translation for the injected durable tool executor."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import suppress
from typing import Any

from agentscope.message import DataBlock, TextBlock, ToolResultState
from agentscope.tool._response import ToolChunk, ToolResponse
from core.agent.context.messages.live_input import render_text_block
from core.agent.loop.hooks.tool_interrupt import interruptible
from core.agent.ports import tool_effect_runtime
from core.foundation.db import engine as db_engine
from core.foundation.harness.registry.gateway_tools import prepare_tool_arguments
from core.foundation.harness.tool_call_context import CURRENT_RUN_BINDING, CURRENT_TOOL_EFFECT
from core.foundation.harness.usage import (
    UsageAttempt,
    attempt_status_for_exception,
    record_tool_usage,
)
from core.foundation.observability.ledger import HarnessUsageLedger
from core.workspace.sandbox.permissions.tickets import call_args

logger = logging.getLogger(__name__)

# Queued once the gateway task finishes; nothing a tool streams can be it.
_END = object()

# Tools that write their own idempotency key: they receive the effect's id as an argument.
_EFFECT_KEYED_TOOLS = frozenset(
    {"create_scheduled_task", "update_scheduled_task", "delete_scheduled_task"}
)


def _response_from_payload(payload: Any) -> ToolResponse:
    raw = payload.get("tool_response") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return ToolResponse(
            content=[render_text_block(json.dumps(payload, ensure_ascii=False, default=str))],
            state=ToolResultState.SUCCESS,
        )
    blocks = []
    for item in raw.get("content") or []:
        if not isinstance(item, dict):
            blocks.append(render_text_block(str(item)))
        elif item.get("type") == "data":
            blocks.append(DataBlock.model_validate(item))
        else:
            blocks.append(TextBlock.model_validate(item))
    state = ToolResultState(str(raw.get("state") or "success"))
    return ToolResponse(
        id=str(raw.get("id") or ""),
        content=blocks,
        state=state,
        metadata=dict(raw.get("metadata") or {}),
    )


def _response_failed(payload: Any) -> bool:
    raw = payload.get("tool_response") if isinstance(payload, dict) else None
    return bool(isinstance(raw, dict) and str(raw.get("state") or "success") != "success")


def _usage_status(response: ToolResponse | None) -> str:
    if response is None:
        return "failed"
    return {ToolResultState.SUCCESS: "success", ToolResultState.INTERRUPTED: "cancelled"}.get(
        response.state, "failed"
    )


class _DurableCall:
    """One tool call as the effect gateway runs it, at most once per effect.

    ``invoke`` runs inside the gateway's task; what the tool streams meanwhile
    goes to ``live_chunks``.
    """

    def __init__(
        self, dispatch: DurableToolDispatch, agent: Any, input_kwargs: dict, next_handler, interrupt
    ) -> None:
        self._dispatch = dispatch
        self._input_kwargs = input_kwargs
        self._next_handler = next_handler
        self._tool_call = input_kwargs.get("tool_call")
        self.run_id = str(getattr(agent.state, "run_id", "") or "")
        self.owner = str(getattr(agent.state, "journal_owner", "") or "")
        self.tool_name = str(getattr(self._tool_call, "name", "") or "")
        self.call_id = str(getattr(self._tool_call, "id", "") or "")
        if not self.run_id or not self.owner or not self.tool_name:
            raise dispatch.gateway.binding_error(
                "tool execution requires a durable run_id and journal_owner binding"
            )
        self.args = prepare_tool_arguments(
            self.tool_name,
            call_args(self._tool_call),
            str(getattr(agent.state, "user_id", "") or ""),
            str(getattr(agent.state, "chat_id", "") or ""),
        )
        self._interrupt = interrupt if dispatch.interruptible(self.tool_name) else None
        self.live_chunks: asyncio.Queue = asyncio.Queue()

    def _handler_kwargs(self, effect: Any) -> dict:
        if effect is None or self.tool_name not in _EFFECT_KEYED_TOOLS:
            return self._input_kwargs
        keyed = json.dumps({**self.args, "tool_effect_id": effect.effect_id}, ensure_ascii=False)
        return {
            **self._input_kwargs,
            "tool_call": self._tool_call.model_copy(update={"input": keyed}),
        }

    async def _run_tool(self, effect: Any) -> ToolResponse | None:
        final, outcome_unknown = None, False
        kwargs = self._handler_kwargs(effect)
        async for item in interruptible(lambda: self._next_handler(**kwargs), self._interrupt):
            # Toolkit normally converts adapter exceptions into ordinary
            # error responses. An ambiguous remote write must retain its
            # ledger meaning across that conversion and stop this run.
            ambiguous = bool((getattr(item, "metadata", None) or {}).get("gateway_outcome_unknown"))
            outcome_unknown = outcome_unknown or ambiguous
            if isinstance(item, ToolResponse):
                final = item
            elif not ambiguous:
                await self.live_chunks.put(item)
        if outcome_unknown:
            raise RuntimeError("cloud write outcome unknown; reconciliation required")
        return final

    async def invoke(self) -> dict:
        effect = CURRENT_TOOL_EFFECT.get()
        started, status = time.monotonic(), "failed"
        binding = CURRENT_RUN_BINDING.set((self.run_id, self.owner))
        try:
            final = await self._run_tool(effect)
            status = _usage_status(final)
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:
            status = attempt_status_for_exception(exc)
            raise
        finally:
            CURRENT_RUN_BINDING.reset(binding)
            if effect is not None:
                await self._record_usage(effect.effect_id, status, time.monotonic() - started)
        if final is None:
            raise self._dispatch.gateway.response_error(
                f"tool {self.tool_name} ended without ToolResponse"
            )
        return {"tool_response": final.model_dump(mode="json")}

    async def _record_usage(self, effect_id: str, status: str, elapsed_s: float) -> None:
        try:
            await record_tool_usage(
                self._dispatch.usage_ledger,
                UsageAttempt(
                    run_id=self.run_id,
                    kind="tool",
                    operation_name=self.tool_name,
                    effect_id=effect_id,
                    status=status,
                    latency_ms=int(elapsed_s * 1_000),
                    metadata={"tool_call_id": self.call_id},
                ),
            )
        except Exception:  # usage cannot change tool execution
            logger.debug("tool usage attempt persistence failed", exc_info=True)


class DurableToolDispatch:
    """Commit durable Intent before every harness-owned tool invocation.

    The final ``ToolResponse`` is committed before it leaves this middleware,
    so the existing AgentScope event/SSE mapping remains unchanged while the
    database becomes authoritative for replay and reconciliation.
    """

    def __init__(self, session_factory=None, registry=None) -> None:  # noqa: ANN001
        self.gateway = tool_effect_runtime(session_factory, registry)
        self.usage_ledger = HarnessUsageLedger(session_factory or db_engine.SessionLocal)

    def interruptible(self, tool_name: str) -> bool:
        check = getattr(self.gateway, "interruptible", None)
        return True if check is None else bool(check(tool_name))

    async def stream(
        self, agent: Any, input_kwargs: dict, next_handler, *, interrupt=None
    ):  # noqa: ANN001
        call = _DurableCall(self, agent, input_kwargs, next_handler, interrupt)
        task = asyncio.create_task(
            self.gateway.execute_outcome(
                run_id=call.run_id,
                owner=call.owner,
                tool_call_id=call.call_id,
                tool_name=call.tool_name,
                args=call.args,
                invoke=call.invoke,
                classify_failure=_response_failed,
            )
        )
        # Every live chunk is queued by ``invoke`` inside this task, so the
        # end marker its completion queues always comes after the last chunk.
        task.add_done_callback(lambda _done: call.live_chunks.put_nowait(_END))
        try:
            while (item := await call.live_chunks.get()) is not _END:
                yield item
            outcome = await task
        finally:
            if not task.done():
                task.cancel()
                with suppress(BaseException):
                    await task
            elif not task.cancelled():
                task.exception()
        response = _response_from_payload(outcome.result)
        if outcome.result_state == "error" and response.state == ToolResultState.SUCCESS:
            response.state = ToolResultState.ERROR
        response.metadata = {
            **dict(response.metadata or {}),
            "effect_id": outcome.effect_id,
            "result_id": outcome.result_id,
        }
        links = getattr(agent.state, "tool_effect_links", None)
        if isinstance(links, dict):
            # The tool's own result metadata rides along (e.g. update_plan's resolved plan).
            links[call.call_id] = dict(response.metadata)
        if not outcome.invoked:
            yield ToolChunk(
                content=list(response.content),
                state=response.state,
                metadata=dict(response.metadata),
            )
        yield response
