"""The only AgentScope-specific translation layer for the neutral HookBus."""

from __future__ import annotations

import inspect
from contextlib import aclosing
from typing import Any

from agentscope.message import Msg
from agentscope.middleware import MiddlewareBase

from core.harness.events import Event, EventSink, thaw_value
from core.harness.hooks import Deferred, HookBus, HookStage, Invocation
from core.harness.ledger import DurableEventStore, HarnessUsageLedger
from core.llm.runtime.context_hook_adapter import (
    append_hook_context, apply_reasoning_hooks, attachment_input,
    context_tool_calls, finish_context_hooks, record_hook_context,
)
from core.llm.runtime.model_selection_adapter import apply_model_selection, model_selection_input
from core.llm.runtime.model_steps import _plain, record_assistant_step
from core.llm.runtime.turn_state import reset_artifact_read_state
from core.models.reasoning_replay import stamp_reasoning_origin


def _restore_like(original: Any, value: Any) -> Any:
    value = thaw_value(value)
    if original is None or value is None:
        return value
    if isinstance(original, Msg):
        if isinstance(value, list):
            return [Msg.model_validate(i) if isinstance(i, dict) else i for i in value]
        if isinstance(value, dict):
            return Msg.model_validate(value)
    if isinstance(original, list) and isinstance(value, (list, tuple)):
        has_msg = any(isinstance(i, Msg) for i in original)
        return [
            _restore_like(original[idx], item) if idx < len(original)
            else (Msg.model_validate(item) if has_msg and isinstance(item, dict) else item)
            for idx, item in enumerate(value)
        ]
    if callable(validate := getattr(type(original), "model_validate", None)) and isinstance(value, dict):
        return validate(value)
    return value


def _message(item: Any) -> Any:
    return Msg.model_validate(item) if isinstance(item, dict) else item


def _context_message(item: Any) -> Any:
    """Coerce message-shaped dictionaries only; other context entries stay as given."""
    if isinstance(item, dict) and {"role", "content"}.issubset(item):
        return Msg.model_validate(item)
    return item


def _write_back(original: Any, snapshot: Deferred, value: Any, convert) -> Any:
    """Turn a hook-patched message list back into framework objects.

    An entry equal to the pre-hook snapshot at the same position keeps its
    original object, so only the messages a hook really changed are rebuilt.
    """
    if not isinstance(value, tuple):
        return None
    before = snapshot.value() if isinstance(original, list) else ()
    if not isinstance(before, tuple):
        before = ()
    return [
        original[index]
        if index < len(before) and item == before[index]
        else convert(thaw_value(item))
        for index, item in enumerate(value)
    ]


def _restore_messages(original: Any, snapshot: Deferred, value: Any) -> Any:
    """Restore neutral message payloads even when the original input was empty."""
    restored = _write_back(original, snapshot, value, _message)
    if restored is not None:
        return restored
    value = thaw_value(value)
    if isinstance(value, dict):
        return Msg.model_validate(value)
    return _restore_like(original, value)


def _restore_context(original: Any, snapshot: Deferred, value: Any) -> Any:
    """Restore message-shaped context without coercing arbitrary dictionaries."""
    restored = _write_back(original, snapshot, value, _context_message)
    if restored is not None:
        return restored
    return _restore_like(original, value)


def adapt_agentscope_event(event: Any, *, run_id: str) -> Invocation | None:
    """Translate public/fake framework events without leaking their classes."""
    name = type(event).__name__
    meta = {"framework_event": name}
    if name == "ModelCallStartEvent":
        model = getattr(event, "model_name", "") or ""
        return Invocation.create(run_id=run_id, stage=HookStage.BEFORE_MODEL, operation_name=str(model or "model"), data={"model": model}, metadata=meta)
    if name == "ModelCallEndEvent":
        return Invocation.create(
            run_id=run_id, stage=HookStage.AFTER_MODEL, operation_name="model",
            data={"response": {"prompt_tokens": int(getattr(event, "input_tokens", 0) or 0), "completion_tokens": int(getattr(event, "output_tokens", 0) or 0)}},
            metadata=meta,
        )
    if name in {"ToolCallStartEvent", "ToolCallEndEvent"}:
        return Invocation.create(
            run_id=run_id, stage=HookStage.BEFORE_TOOL,
            operation_name=str(getattr(event, "tool_call_name", "") or "tool"),
            data={"tool_args": {}, "metadata": {"tool_call_id": getattr(event, "tool_call_id", "") or ""}},
            metadata=meta,
        )
    if name == "ToolResultEndEvent":
        return Invocation.create(
            run_id=run_id, stage=HookStage.AFTER_TOOL,
            operation_name=str(getattr(event, "tool_call_name", "") or "tool"),
            data={"tool_result": {"state": str(getattr(event, "state", "") or "")}, "metadata": {"tool_call_id": getattr(event, "tool_call_id", "") or ""}},
            metadata=meta,
        )
    return None


def build_hook_bus() -> HookBus:
    return HookBus(event_sink=EventSink(DurableEventStore()), usage_recorder=HarnessUsageLedger())


class AgentScopeHookAdapter(MiddlewareBase):
    """Translate AgentScope middleware callbacks into stable hook stages."""

    def __init__(self, bus: HookBus | None = None, *, permission_policy=None, durable_tools=False) -> None:
        from core.llm.runtime.tool_execution_adapter import DurableToolDispatch

        self.bus = bus or build_hook_bus()
        self.permission_policy = permission_policy
        self.tool_interrupt = None
        self.deliveries = None  # core.llm.tools.deliveries.Deliveries of a run that delivers files
        self.tool_dispatch = DurableToolDispatch() if durable_tools else None

    @staticmethod
    def _run_id(agent: Any) -> str:
        return str(getattr(getattr(agent, "state", None), "run_id", "") or "")

    async def _stage(
        self, stage: HookStage, agent: Any, *, operation_name: str, data: dict[str, Any] | None = None,
    ) -> Invocation:
        """Run one stage. A stage nobody registered for is skipped outright;
        expensive payload fields are ``Deferred`` and built only when read."""
        if not self.bus.has_hooks(stage):
            return Invocation(run_id=self._run_id(agent), stage=stage, operation_name=operation_name)
        return await self.bus.enforce(
            Invocation.create(run_id=self._run_id(agent), stage=stage, operation_name=operation_name, data=data or {})
        )

    async def _observe_event(self, event: Any, run_id: str) -> None:
        if (inv := adapt_agentscope_event(event, run_id=run_id)) is None:
            return
        await self.bus.event_sink.publish(Event.create(
            run_id=run_id, event_type="framework_invocation", phase=inv.stage.value,
            payload={"operation_name": inv.operation_name, "data": inv.data, "metadata": inv.metadata},
        ))

    async def on_reply(self, agent: Any, input_kwargs: dict, next_handler):
        from core.models.usage import model_usage_scope

        run_id = self._run_id(agent)
        with model_usage_scope(run_id, self.bus.usage_recorder):
            selected = await self._stage(
                HookStage.BEFORE_RUN, agent, operation_name="agent_reply",
                data={"metadata": {"framework": "agentscope"}, "runtime": model_selection_input(agent)},
            )
            apply_model_selection(agent, selected)
            reset_artifact_read_state()
            state = getattr(agent, "state", None)
            context = getattr(state, "context", None)
            inputs = input_kwargs.get("inputs")
            messages_snapshot = Deferred(lambda: _plain(inputs))
            context_snapshot = Deferred(lambda: _plain(context))
            transformed = await self._stage(
                HookStage.TRANSFORM_CONTEXT, agent, operation_name="agent_reply",
                data={
                    "runtime": _plain(attachment_input(agent)),
                    "context_items": [],
                    "messages": messages_snapshot,
                    "context": context_snapshot,
                    "tool_calls": Deferred(lambda: context_tool_calls(context)),
                },
            )
            invoke_kwargs = dict(input_kwargs)
            if "messages" in transformed.patched_fields and transformed.data["messages"] is not None:
                invoke_kwargs["inputs"] = _restore_messages(
                    inputs, messages_snapshot, transformed.data["messages"]
                )
            if (
                state is not None
                and "context" in transformed.patched_fields
                and transformed.data["context"] is not None
            ):
                state.context = _restore_context(context, context_snapshot, transformed.data["context"])
            await record_hook_context(
                agent, append_hook_context(agent, transformed), before_input=True
            )
            while True:
                final_output = None
                async for event in next_handler(**invoke_kwargs):
                    await self._observe_event(event, run_id)
                    if isinstance(event, Msg):
                        if final_output is not None:
                            yield final_output
                        final_output = event
                    else:
                        yield event
                continue_run = await finish_context_hooks(self, agent, final_output, _plain)
                if final_output is not None:
                    yield final_output
                if not continue_run:
                    break
                invoke_kwargs = {**invoke_kwargs, "inputs": None}

    async def on_reasoning(self, agent: Any, input_kwargs: dict, next_handler):
        from core.models.usage import model_usage_scope

        with model_usage_scope(self._run_id(agent), self.bus.usage_recorder):
            input_kwargs = await apply_reasoning_hooks(self, agent, input_kwargs, _plain, _restore_context)
            async for event in next_handler(**input_kwargs):
                yield event

    @staticmethod
    def _record_model_step(agent: Any, current_model: Any, response: Any) -> None:
        content = getattr(response, "content", None)
        if not getattr(response, "is_last", True) or content is None:
            return
        ledger = getattr(getattr(agent, "state", None), "pending_model_steps", None)
        if ledger is not None:
            ledger.append(record_assistant_step(
                list(content),
                provider=str(getattr(current_model, "provider_id", "") or ""),
                model=str(getattr(current_model, "model", "") or ""),
                protocol=str(getattr(current_model, "wire_protocol", "") or ""),
            ))
        stamp_reasoning_origin(content, current_model)

    async def on_model_call(self, agent: Any, input_kwargs: dict, next_handler):
        current_model = input_kwargs.get("current_model")
        model_name = str(getattr(current_model, "model", "") or "")
        op_name = model_name or "model"
        await self._stage(
            HookStage.BEFORE_MODEL, agent, operation_name=op_name,
            data={
                "model": model_name,
                "messages": Deferred(lambda: _plain(input_kwargs.get("messages"))),
                "parameters": Deferred(lambda: {
                    "tools": _plain(input_kwargs.get("tools")),
                    "tool_choice": _plain(input_kwargs.get("tool_choice")),
                }),
            },
        )
        response = await next_handler(**input_kwargs)
        if not inspect.isasyncgen(response):
            await self._stage(
                HookStage.AFTER_MODEL,
                agent,
                operation_name=op_name,
                data={"response": Deferred(lambda: _plain(response)), "metadata": {}},
            )
            self._record_model_step(agent, current_model, response)
            return response

        async def patched_stream():
            pending = None
            async for item in response:
                if pending is not None:
                    yield pending
                pending = item
            await self._stage(
                HookStage.AFTER_MODEL,
                agent,
                operation_name=op_name,
                data={"response": Deferred(lambda final=pending: _plain(final)), "metadata": {}},
            )
            self._record_model_step(agent, current_model, pending)
            if pending is not None:
                yield pending

        return patched_stream()

    async def on_acting(self, agent: Any, input_kwargs: dict, next_handler):
        from core.llm.runtime.tool_result_adapter import run_tool

        async with aclosing(run_tool(self, agent, input_kwargs, next_handler, _plain)) as stream:
            async for event in stream:
                yield event
