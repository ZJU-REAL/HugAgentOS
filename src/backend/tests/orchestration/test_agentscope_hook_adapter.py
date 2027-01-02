"""AgentScope fake events map to stable neutral Invocations."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from core.agent.loop.hooks.agentscope_hook_adapter import AgentScopeHookAdapter
from core.foundation.harness.hooks import Decision, HookBus, HookContractError, HookSpec, HookStage


@pytest.mark.asyncio
async def test_adapter_applies_context_and_observes_model_result():
    bus = HookBus()
    bus.register(
        HookSpec(
            "context",
            HookStage.TRANSFORM_CONTEXT,
            lambda invocation: Decision.modify(
                {"messages": ["changed"], "context": {"source": "hook"}}
            ),
            mutable_fields=frozenset({"messages", "context"}),
        )
    )
    adapter = AgentScopeHookAdapter(bus)
    agent = SimpleNamespace(
        state=SimpleNamespace(run_id="run-adapter", context={"source": "old"})
    )

    seen_reply = {}

    async def reply_handler(**kwargs):
        seen_reply.update(kwargs)
        if False:
            yield None

    assert [
        item async for item in adapter.on_reply(agent, {"inputs": "old"}, reply_handler)
    ] == []
    assert seen_reply == {"inputs": ["changed"]}
    assert agent.state.context == {"source": "hook"}

    seen_model = {}

    async def model_handler(**kwargs):
        seen_model.update(kwargs)
        return {"answer": "original"}

    result = await adapter.on_model_call(
        agent,
        {
            "current_model": SimpleNamespace(model="original-model", max_retries=0),
            "messages": ["original-prompt"],
            "tools": [],
            "tool_choice": None,
        },
        model_handler,
    )
    assert seen_model["current_model"].model == "original-model"
    assert seen_model["messages"] == ["original-prompt"]
    assert seen_model["tools"] == []
    assert result == {"answer": "original"}


def test_model_and_tool_inputs_are_read_only_at_post_manifest_permission_seams():
    bus = HookBus()
    with pytest.raises(HookContractError, match="outside before_model"):
        bus.register(
            HookSpec(
                "rewrite-model",
                HookStage.BEFORE_MODEL,
                lambda invocation: Decision.modify({"model": "unsafe"}),
                mutable_fields=frozenset({"model"}),
            )
        )
    with pytest.raises(HookContractError, match="outside before_tool"):
        bus.register(
            HookSpec(
                "rewrite-tool",
                HookStage.BEFORE_TOOL,
                lambda invocation: Decision.modify({"tool_args": {"unsafe": True}}),
                mutable_fields=frozenset({"tool_args"}),
            )
        )
