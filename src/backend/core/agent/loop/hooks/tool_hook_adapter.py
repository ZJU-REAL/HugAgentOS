"""Translate neutral tool decisions; arguments remain immutable after admission."""
import asyncio
from contextlib import aclosing, nullcontext

from agentscope.tool._response import ToolResponse

from core.foundation.harness.events import thaw_value
from core.foundation.harness.hooks import DecisionKind, HookRejected, HookPaused, HookStage, Invocation, Deferred
from core.foundation.harness.tool_call_context import CURRENT_TOOL_CALL_ID
from core.agent.context.model_steps import plain_value
from core.agent.loop.hooks.context_hook_adapter import append_hook_context
from core.agent.loop.hooks.tool_interrupt import interruptible


async def _tool_admission(adapter, agent, tool_call, args):
    state = agent.state
    raw_input = getattr(tool_call, "input", None)
    ontology_runtime = getattr(state, "ontology_runtime", None)
    outcome = await adapter.bus.run(Invocation.create(
        run_id=adapter.run_id(agent), stage=HookStage.BEFORE_TOOL,
        operation_name=str(getattr(tool_call, "name", "") or "tool"),
        # Built only for a hook that reads them.
        data={"tool_args": args, "raw_input": Deferred(lambda: plain_value(raw_input)),
              "ontology_runtime": Deferred(lambda: plain_value(ontology_runtime)),
              "identity": {"journal_owner": getattr(state, "journal_owner", ""), "user_id": getattr(state, "user_id", ""), "chat_id": getattr(state, "chat_id", "")},
              "context_items": [], "metadata": {"tool_call_id": getattr(tool_call, "id", "")}},
    ))
    updated = outcome.invocation
    # Unpatched, the state already holds the runtime the hooks saw.
    if "ontology_runtime" in updated.patched_fields and updated.data["ontology_runtime"] is not None:
        state.ontology_runtime = thaw_value(updated.data["ontology_runtime"])
        state.ontology_enabled = bool(state.ontology_runtime.get("enabled"))
    append_hook_context(agent, updated)
    response = updated.data.get("tool_response")
    if outcome.decision.kind == DecisionKind.REJECT:
        if response is None:
            raise HookRejected(outcome.decision.reason)
        return ToolResponse.model_validate(thaw_value(response))
    if outcome.decision.kind == DecisionKind.PAUSE:
        raise HookPaused(outcome.decision.reason)
    return None


async def permission_dispatch(adapter, agent, input_kwargs, next_handler):
    """Execute an admitted tool call under its permission ticket and stamp the audit on its result."""
    call_id = str(getattr(input_kwargs.get("tool_call"), "id", "") or "")
    policy = adapter.permission_policy
    scope = policy.bind(call_id) if policy is not None else nullcontext(None)
    with scope as audit:
        async with aclosing(execute_tool(adapter, agent, input_kwargs, next_handler)) as executed:
            async for item in executed:
                if isinstance(item, ToolResponse) and audit is not None:
                    item.metadata = {**dict(item.metadata or {}), "permission": audit}
                yield item


async def tool_admission(adapter, agent, tool_call, args):
    call_id = str(getattr(tool_call, "id", "") or "")
    try:
        result = await _tool_admission(adapter, agent, tool_call, args)
    except BaseException:
        if adapter.permission_policy is not None:
            adapter.permission_policy.discard(call_id)
        raise
    if result is not None and adapter.permission_policy is not None:
        adapter.permission_policy.discard(call_id)
    return result


async def execute_tool(adapter, agent, input_kwargs, next_handler):
    call = input_kwargs.get("tool_call")
    call_id = str(getattr(call, "id", "") or "")
    prepared = getattr(agent, "_jx_prepared_capabilities", None)
    if prepared is not None:
        await asyncio.to_thread(prepared.validate, user_id=str(getattr(agent.state, "user_id", "") or ""))
        await asyncio.to_thread(prepared.record_tool_scope, call_id, str(getattr(call, "name", "") or ""))
    interrupt = _interrupt_waiter(adapter, agent)
    token = CURRENT_TOOL_CALL_ID.set(call_id)
    try:
        stream = (adapter.tool_dispatch.stream(agent, input_kwargs, next_handler, interrupt=interrupt)
                  if adapter.tool_dispatch is not None
                  else interruptible(lambda: next_handler(**input_kwargs), interrupt))
        async with aclosing(stream):
            async for item in stream:
                yield item
    finally:
        CURRENT_TOOL_CALL_ID.reset(token)


def _interrupt_waiter(adapter, agent):
    """A waiter that returns once the user steers this run, or None when the
    run's steering policy lets running tools finish."""
    policy = getattr(adapter, "tool_interrupt", None)
    run_id = adapter.run_id(agent)
    if policy is None or not run_id or not getattr(policy, "interrupt_tools", False):
        return None
    return lambda: policy.wait_for_steer(run_id)
