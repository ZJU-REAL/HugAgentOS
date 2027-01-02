"""SDK result buffering and conversion around neutral tool hooks."""
import json
from contextlib import aclosing
from agentscope.tool._response import ToolChunk, ToolResponse
from core.foundation.harness.events import thaw_value
from core.foundation.harness.hooks import Deferred, HookStage
from core.agent.context.model_steps import plain_value
from core.agent.citations.hook import citation_candidate
from core.agent.citations.allocator import resolve_allocator
from core.agent.loop.hooks.context_hook_adapter import append_hook_context
from core.agent.loop.hooks.tool_hook_adapter import tool_admission, permission_dispatch


async def run_tool(adapter, agent, input_kwargs, next_handler):
    call = input_kwargs.get("tool_call")
    raw = getattr(call, "input", "") or "{}"
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        args = {"_raw": str(raw)}
    name = str(getattr(call, "name", "") or "tool")
    final = await tool_admission(adapter, agent, call, args)
    buffered = []
    buffer_result = citation_candidate(name)
    exposed = False
    if final is not None:
        buffered.append(ToolChunk(content=list(final.content), state=final.state, metadata=dict(final.metadata or {})))
    else:
        async with aclosing(permission_dispatch(adapter, agent, input_kwargs, next_handler)) as stream:
            async for event in stream:
                if isinstance(event, ToolResponse):
                    final = event
                elif buffer_result:
                    buffered.append(event)
                else:
                    exposed = True
                    yield event
    if buffer_result:
        resolve_allocator(agent)
    result = Deferred(lambda response=final: plain_value(response))
    observed = await adapter.run_stage(
        HookStage.AFTER_TOOL, agent, operation_name=name,
        data={"tool_result": result, "context_items": [], "result_exposed": exposed,
              "metadata": {"tool_call_id": str(getattr(call, "id", "") or "")}},
    )
    append_hook_context(agent, observed)
    patched = observed.data["tool_result"] if "tool_result" in observed.patched_fields else None
    if patched is not None and patched != result.value():
        final = ToolResponse.model_validate(thaw_value(patched))
        yield ToolChunk(content=list(final.content), state=final.state, metadata=dict(final.metadata or {}))
    else:
        for event in buffered:
            yield event
    if final is not None:
        yield final
