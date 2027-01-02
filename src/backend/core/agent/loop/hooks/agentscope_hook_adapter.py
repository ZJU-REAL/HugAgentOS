"""The only AgentScope-specific translation layer for the neutral HookBus."""

from __future__ import annotations

import inspect
import logging
from contextlib import aclosing
from typing import Any

from agentscope.message import Msg
from agentscope.middleware import MiddlewareBase
from core.agent.context.model_steps import plain_value, record_assistant_step
from core.agent.loop import model_cache
from core.agent.loop.artifact_reads import reset_artifact_read_state
from core.agent.loop.hooks.context_hook_adapter import (
    append_hook_context,
    apply_reasoning_hooks,
    context_tool_calls,
    finish_context_hooks,
    record_hook_context,
    restore_context,
    restore_messages,
    state_fields,
)
from core.agent.loop.hooks.tool_execution_adapter import DurableToolDispatch
from core.agent.loop.hooks.tool_result_adapter import run_tool
from core.foundation.harness.events import Event, EventSink
from core.foundation.harness.hooks import Deferred, HookBus, HookStage, Invocation
from core.foundation.observability.ledger import DurableEventStore, HarnessUsageLedger
from core.models.chat.reasoning_replay import stamp_reasoning_origin
from core.models.usage import instrument_model_usage, model_usage_scope

logger = logging.getLogger(__name__)

# State a hook may read when it selects the run's model, and when it adds attachments.
_MODEL_SELECTION_FIELDS = {
    "model_pinned": False,
    "model_provider_id": "",
    "chat_mode": None,
    "enable_thinking": True,
}
_ATTACHMENT_FIELDS = {
    "uploaded_files": [],
    "historical_files": [],
    "user_id": "",
    "model_provider_id": "",
    "vision_evidence_text": "",
}


# Framework events recorded as evidence; everything else, every token included, passes unseen.
_OBSERVED_EVENTS = frozenset(
    {
        "ModelCallStartEvent",
        "ModelCallEndEvent",
        "ToolCallStartEvent",
        "ToolCallEndEvent",
        "ToolResultEndEvent",
    }
)


def _adapt_event(event: Any, *, run_id: str) -> Invocation:
    """Describe an observed framework event without leaking its class."""
    name = type(event).__name__
    meta = {"framework_event": name}
    if name == "ModelCallStartEvent":
        model = getattr(event, "model_name", "") or ""
        return Invocation.create(
            run_id=run_id,
            stage=HookStage.BEFORE_MODEL,
            operation_name=str(model or "model"),
            data={"model": model},
            metadata=meta,
        )
    if name == "ModelCallEndEvent":
        return Invocation.create(
            run_id=run_id,
            stage=HookStage.AFTER_MODEL,
            operation_name="model",
            data={
                "response": {
                    "prompt_tokens": int(getattr(event, "input_tokens", 0) or 0),
                    "completion_tokens": int(getattr(event, "output_tokens", 0) or 0),
                }
            },
            metadata=meta,
        )
    if name in {"ToolCallStartEvent", "ToolCallEndEvent"}:
        return Invocation.create(
            run_id=run_id,
            stage=HookStage.BEFORE_TOOL,
            operation_name=str(getattr(event, "tool_call_name", "") or "tool"),
            data={
                "tool_args": {},
                "metadata": {"tool_call_id": getattr(event, "tool_call_id", "") or ""},
            },
            metadata=meta,
        )
    return Invocation.create(
        run_id=run_id,
        stage=HookStage.AFTER_TOOL,
        operation_name=str(getattr(event, "tool_call_name", "") or "tool"),
        data={
            "tool_result": {"state": str(getattr(event, "state", "") or "")},
            "metadata": {"tool_call_id": getattr(event, "tool_call_id", "") or ""},
        },
        metadata=meta,
    )


def model_selection_input(agent: Any) -> dict[str, Any]:
    return state_fields(agent, _MODEL_SELECTION_FIELDS)


def apply_model_selection(agent: Any, invocation: Invocation) -> None:
    """Put the model a BEFORE_RUN hook selected on the agent."""
    selection = invocation.data.get("model_selection")
    if selection is None:
        return
    try:
        # Assembly resolved the same selection through the same cache, so this is
        # the instance the agent already holds unless the configuration moved on.
        agent.model = model_cache.model_for_selection(selection)
        if invocation.run_id:
            instrument_model_usage(agent.model)
    except Exception as exc:
        # Model refresh is optional; retain the factory's existing model on error.
        logger.warning("[dynamic_model] failed: %s", exc)


def build_hook_bus() -> HookBus:
    return HookBus(event_sink=EventSink(DurableEventStore()), usage_recorder=HarnessUsageLedger())


class AgentScopeHookAdapter(MiddlewareBase):
    """Translate AgentScope middleware callbacks into stable hook stages."""

    def __init__(
        self, bus: HookBus | None = None, *, permission_policy=None, durable_tools=False
    ) -> None:
        self.bus = bus or build_hook_bus()
        self.permission_policy = permission_policy
        self.tool_interrupt = None
        self.deliveries = (
            None  # core.agent.tools.sandbox.deliveries.Deliveries of a run that delivers files
        )
        self.tool_dispatch = DurableToolDispatch() if durable_tools else None

    @staticmethod
    def run_id(agent: Any) -> str:
        return str(getattr(getattr(agent, "state", None), "run_id", "") or "")

    async def run_stage(
        self,
        stage: HookStage,
        agent: Any,
        *,
        operation_name: str,
        data: dict[str, Any] | None = None,
    ) -> Invocation:
        """Run one stage. A stage nobody registered for is skipped outright;
        expensive payload fields are ``Deferred`` and built only when read."""
        if not self.bus.has_hooks(stage):
            return Invocation(run_id=self.run_id(agent), stage=stage, operation_name=operation_name)
        return await self.bus.enforce(
            Invocation.create(
                run_id=self.run_id(agent),
                stage=stage,
                operation_name=operation_name,
                data=data or {},
            )
        )

    async def _observe_event(self, event: Any, run_id: str) -> None:
        inv = _adapt_event(event, run_id=run_id)
        await self.bus.event_sink.publish(
            Event.create(
                run_id=run_id,
                event_type="framework_invocation",
                phase=inv.stage.value,
                payload={
                    "operation_name": inv.operation_name,
                    "data": inv.data,
                    "metadata": inv.metadata,
                },
            )
        )

    async def on_reply(self, agent: Any, input_kwargs: dict, next_handler):
        run_id = self.run_id(agent)
        with model_usage_scope(run_id, self.bus.usage_recorder):
            selected = await self.run_stage(
                HookStage.BEFORE_RUN,
                agent,
                operation_name="agent_reply",
                data={
                    "metadata": {"framework": "agentscope"},
                    "runtime": model_selection_input(agent),
                },
            )
            apply_model_selection(agent, selected)
            reset_artifact_read_state()
            state = getattr(agent, "state", None)
            context = getattr(state, "context", None)
            inputs = input_kwargs.get("inputs")
            messages_snapshot = Deferred(lambda: plain_value(inputs))
            context_snapshot = Deferred(lambda: plain_value(context))
            transformed = await self.run_stage(
                HookStage.TRANSFORM_CONTEXT,
                agent,
                operation_name="agent_reply",
                data={
                    "runtime": plain_value(state_fields(agent, _ATTACHMENT_FIELDS)),
                    "context_items": [],
                    "messages": messages_snapshot,
                    "context": context_snapshot,
                    "tool_calls": Deferred(lambda: context_tool_calls(context)),
                },
            )
            invoke_kwargs = dict(input_kwargs)
            if (
                "messages" in transformed.patched_fields
                and transformed.data["messages"] is not None
            ):
                invoke_kwargs["inputs"] = restore_messages(
                    inputs, messages_snapshot, transformed.data["messages"]
                )
            if (
                state is not None
                and "context" in transformed.patched_fields
                and transformed.data["context"] is not None
            ):
                state.context = restore_context(
                    context, context_snapshot, transformed.data["context"]
                )
            await record_hook_context(
                agent, append_hook_context(agent, transformed), before_input=True
            )
            while True:
                final_output = None
                async for event in next_handler(**invoke_kwargs):
                    if type(event).__name__ in _OBSERVED_EVENTS:
                        await self._observe_event(event, run_id)
                    if isinstance(event, Msg):
                        if final_output is not None:
                            yield final_output
                        final_output = event
                    else:
                        yield event
                continue_run = await finish_context_hooks(self, agent, final_output)
                if final_output is not None:
                    yield final_output
                if not continue_run:
                    break
                invoke_kwargs = {**invoke_kwargs, "inputs": None}

    async def on_reasoning(self, agent: Any, input_kwargs: dict, next_handler):
        with model_usage_scope(self.run_id(agent), self.bus.usage_recorder):
            input_kwargs = await apply_reasoning_hooks(self, agent, input_kwargs)
            async for event in next_handler(**input_kwargs):
                yield event

    @staticmethod
    def _record_model_step(agent: Any, current_model: Any, response: Any) -> None:
        content = getattr(response, "content", None)
        if not getattr(response, "is_last", True) or content is None:
            return
        ledger = getattr(getattr(agent, "state", None), "pending_model_steps", None)
        if ledger is not None:
            ledger.append(
                record_assistant_step(
                    list(content),
                    provider=str(getattr(current_model, "provider_id", "") or ""),
                    model=str(getattr(current_model, "model", "") or ""),
                    protocol=str(getattr(current_model, "wire_protocol", "") or ""),
                )
            )
        stamp_reasoning_origin(content, current_model)

    async def on_model_call(self, agent: Any, input_kwargs: dict, next_handler):
        current_model = input_kwargs.get("current_model")
        model_name = str(getattr(current_model, "model", "") or "")
        op_name = model_name or "model"
        await self.run_stage(
            HookStage.BEFORE_MODEL,
            agent,
            operation_name=op_name,
            data={
                "model": model_name,
                "messages": Deferred(lambda: plain_value(input_kwargs.get("messages"))),
                "parameters": Deferred(
                    lambda: {
                        "tools": plain_value(input_kwargs.get("tools")),
                        "tool_choice": plain_value(input_kwargs.get("tool_choice")),
                    }
                ),
            },
        )
        response = await next_handler(**input_kwargs)
        if not inspect.isasyncgen(response):
            await self.run_stage(
                HookStage.AFTER_MODEL,
                agent,
                operation_name=op_name,
                data={"response": Deferred(lambda: plain_value(response)), "metadata": {}},
            )
            self._record_model_step(agent, current_model, response)
            return response

        async def patched_stream():
            pending = None
            async for item in response:
                if pending is not None:
                    yield pending
                pending = item
            await self.run_stage(
                HookStage.AFTER_MODEL,
                agent,
                operation_name=op_name,
                data={
                    "response": Deferred(lambda final=pending: plain_value(final)),
                    "metadata": {},
                },
            )
            self._record_model_step(agent, current_model, pending)
            if pending is not None:
                yield pending

        return patched_stream()

    async def on_acting(self, agent: Any, input_kwargs: dict, next_handler):
        async with aclosing(run_tool(self, agent, input_kwargs, next_handler)) as stream:
            async for event in stream:
                yield event
