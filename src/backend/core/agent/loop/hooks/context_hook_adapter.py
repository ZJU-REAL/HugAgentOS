"""Translate neutral context additions at the framework boundary."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from agentscope.message import Msg
from agentscope.tool import ToolChoice
from core.agent.constants import CONTEXT_SEQUENCE_STRIDE
from core.agent.context.items import ContextItem
from core.agent.context.messages.live_input import append_state_context_item, next_context_sequence
from core.agent.context.model_steps import plain_value, record_context_step
from core.agent.loop import pinned_files
from core.agent.loop.hooks.finish_guard import finish_deliveries
from core.foundation.harness.constants import POLICY_HEAD_TAIL
from core.foundation.harness.events import thaw_value
from core.foundation.harness.hooks import Deferred, HookStage


def state_fields(agent, defaults):
    """The listed fields of the agent's state, with their defaults where it has none."""
    state = getattr(agent, "state", None)
    return {name: getattr(state, name, default) for name, default in defaults.items()}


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
            (
                _restore_like(original[idx], item)
                if idx < len(original)
                else (Msg.model_validate(item) if has_msg and isinstance(item, dict) else item)
            )
            for idx, item in enumerate(value)
        ]
    if callable(validate := getattr(type(original), "model_validate", None)) and isinstance(
        value, dict
    ):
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
        (
            original[index]
            if index < len(before) and item == before[index]
            else convert(thaw_value(item))
        )
        for index, item in enumerate(value)
    ]


def restore_messages(original: Any, snapshot: Deferred, value: Any) -> Any:
    """Restore neutral message payloads even when the original input was empty."""
    restored = _write_back(original, snapshot, value, _message)
    if restored is not None:
        return restored
    value = thaw_value(value)
    if isinstance(value, dict):
        return Msg.model_validate(value)
    return _restore_like(original, value)


def restore_context(original: Any, snapshot: Deferred, value: Any) -> Any:
    """Restore message-shaped context without coercing arbitrary dictionaries."""
    restored = _write_back(original, snapshot, value, _context_message)
    if restored is not None:
        return restored
    return _restore_like(original, value)


def context_tool_calls(messages):
    """``id``/``name``/``input`` of every tool call in the context, in order.

    Read straight off the blocks: hooks that only need the call history (plan
    replay) never pay for serializing the whole context.
    """
    calls = []
    for message in messages if isinstance(messages, (list, tuple)) else ():
        content = (
            message.get("content")
            if isinstance(message, Mapping)
            else getattr(message, "content", None)
        )
        if not isinstance(content, (list, tuple)):
            continue
        for block in content:
            if isinstance(block, Mapping):
                read = block.get
            else:

                def read(key, block=block):
                    return getattr(block, key, None)

            if read("type") == "tool_call":
                calls.append({"id": read("id"), "name": read("name"), "input": read("input")})
    return calls


def append_hook_context(agent, invocation):
    appended = []
    items = invocation.data.get("context_items", ())
    # One scan per batch: each appended item carries its explicit created_seq,
    # so the next free sequence is exactly one stride above it.
    sequence = next_context_sequence(agent.state.context) if items else 0
    for item in items:
        item = thaw_value(item)
        origin = item["origin"]
        context_item = ContextItem.create(
            item_id=f"{origin}:{sequence}",
            kind=item["kind"],
            origin=origin,
            trust=item["trust"],
            visibility="model",
            priority=item["priority"],
            token_budget=item["token_budget"],
            truncation_policy=item.get("truncation_policy", POLICY_HEAD_TAIL),
            content=item["content"],
            cache_class="dynamic",
            created_seq=sequence,
            render_role="user",
            message_group=f"{origin}:{sequence}",
        )
        append_state_context_item(agent.state, context_item)
        appended.append(context_item)
        sequence += CONTEXT_SEQUENCE_STRIDE
    return appended


# A steer is persisted as its own user row by the chat runtime; recording the
# injection as well would replay the instruction twice.
_NOT_RECORDED_KINDS = frozenset({"steer"})


async def record_hook_context(agent, items, *, before_input):
    """Keep injected blocks in the turn's step record so the next turn replays them.

    Only the reply and reasoning stages call this: their blocks sit at a clear
    position (before the user's message / before a model call). Tool-stage
    injections can land between a call and its result and are not replayed.
    """
    ledger = getattr(getattr(agent, "state", None), "pending_model_steps", None)
    if ledger is None:
        return
    for item in items:
        if item.kind in _NOT_RECORDED_KINDS:
            continue
        if isinstance(item.content, (list, tuple)):  # may carry media → blob table write
            step = await asyncio.to_thread(record_context_step, item, before_input=before_input)
        else:
            step = record_context_step(item, before_input=before_input)
        ledger.append(step)


def _identity(state):
    return {"chat_id": getattr(state, "chat_id", None), "user_id": getattr(state, "user_id", None)}


async def apply_reasoning_hooks(adapter, agent, input_kwargs):
    """Run the hooks that see the context before a model call; returns the call's arguments."""
    state = agent.state
    context = state.context
    snapshot = Deferred(lambda: plain_value(context))
    transformed = await adapter.run_stage(
        HookStage.TRANSFORM_CONTEXT,
        agent,
        operation_name="agent_reasoning",
        data={
            "identity": _identity(state),
            "context": snapshot,
            "tool_calls": Deferred(lambda: context_tool_calls(context)),
            "context_items": [],
            "tool_choice": plain_value(input_kwargs.get("tool_choice")),
            "runtime": {
                "pinned_file_ids": list(pinned_files.get_pinned_file_ids()),
                "cur_iter": getattr(state, "cur_iter", 0),
                "reply_id": getattr(state, "reply_id", ""),
                "max_iters": getattr(getattr(agent, "react_config", None), "max_iters", 0),
            },
        },
    )
    patched = transformed.patched_fields
    if "context" in patched and transformed.data["context"] is not None:
        state.context = restore_context(context, snapshot, transformed.data["context"])
    await record_hook_context(agent, append_hook_context(agent, transformed), before_input=False)
    delivery = transformed.data.get("steer_delivery")
    await adapter.run_stage(
        HookStage.AFTER_CONTEXT,
        agent,
        operation_name="agent_reasoning",
        data={"steer_delivery": delivery},
    )
    if delivery is not None:
        state.steer_delivery = thaw_value(delivery)
    choice = transformed.data.get("tool_choice") if "tool_choice" in patched else None
    if choice is not None:
        return {**input_kwargs, "tool_choice": ToolChoice.model_validate(thaw_value(choice))}
    return input_kwargs


async def finish_context_hooks(adapter, agent, output):
    """Ask the hooks whether the run goes on, and settle its files when it does not."""
    result = await adapter.run_stage(
        HookStage.BEFORE_FINISH,
        agent,
        operation_name="agent_reply",
        data={
            "output": Deferred(lambda: plain_value(output)),
            "metadata": {},
            "identity": _identity(agent.state),
            "runtime": {
                "pinned_file_ids": list(pinned_files.get_pinned_file_ids()),
                "agent_pinned": pinned_files.agent_pinned(),
                "finish_pins_completed": getattr(adapter, "finish_pins_completed", False),
            },
        },
    )
    if result.data.get("continue_run"):
        return True
    if (deliveries := adapter.deliveries) is not None:
        if await finish_deliveries(deliveries, list(result.data.get("pin_file_ids") or ())):
            adapter.finish_pins_completed = True
    return False
