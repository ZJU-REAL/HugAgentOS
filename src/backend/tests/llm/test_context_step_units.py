"""Budget selection works on whole ReAct steps, never on single blocks.

Reasoning is never shortened or evicted apart from the step that produced it; a step
keeps its tool calls and their results together; the turn in progress is protected; and
pressure is resolved by pruning old tool outputs before cutting whole steps from the
oldest end.
"""

import pytest
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock
from core.agent.context.assembler import ContextAssembler
from core.agent.context.messages.adapter import AgentScopeContextAdapter
from core.agent.context.messages.history import session_to_msgs
from core.agent.context.model_steps import record_assistant_step, replay_rows
from core.foundation.harness.constants import (
    KIND_THINKING,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    KIND_USER_INPUT,
    POLICY_NEVER,
)
from core.models.chat.factory import ReasoningEchoChatFormatter
from tests.llm.context_test_support import request_message


def _rows(question, *blocks, output=None, answer="旧答案"):
    """One stored turn: the question, a step with ``blocks``, its tool result, the answer."""
    rows = [{"role": "user", "content": question}]
    if blocks:
        rows.append({"role": "assistant", "content": list(blocks)})
    if output is not None:
        result = {"type": "tool_result", "id": blocks[-1]["id"], "name": "s", "output": output}
        rows.append({"role": "tool", "content": [result]})
    return [*rows, {"role": "assistant", "content": [{"type": "text", "text": answer}]}]


def _call(call_id):
    return {"type": "tool_call", "id": call_id, "name": "s", "input": "{}"}


def _live_turn(thinking="思考", result="结果"):
    """What AgentScope accumulates for one turn: think → call → result → think → answer."""
    return Msg(
        name="assistant",
        role="assistant",
        content=[
            ThinkingBlock(type="thinking", thinking=thinking),
            ToolCallBlock(type="tool_call", id="c1", name="search", input="{}"),
            ToolResultBlock(type="tool_result", id="c1", name="search", output=result),
            ThinkingBlock(type="thinking", thinking="再想"),
            TextBlock(type="text", text="答案"),
        ],
    )


def _assemble(messages, budget):
    adapter = AgentScopeContextAdapter()
    items = adapter.items_from_messages(messages)
    assembly = ContextAssembler(total_budget=budget).assemble(items)
    return items, assembly, adapter.messages_from_items(assembly.included)


def _outputs(messages):
    blocks = [b for m in messages for b in m.get_content_blocks()]
    return [b.output for b in blocks if b.type == "tool_result"]


def test_each_request_stays_ahead_of_the_turn_it_triggered():
    """Regression: the turn's tool calls used to sort before the request, so the model read
    its own finished work first, took the ask for a new one and ran the turn again."""
    context = [request_message([]), _live_turn()]
    context += [request_message(context), _live_turn()]
    _, _, rendered = _assemble(context, budget=200_000)
    positions = [i for i, message in enumerate(rendered) if message.role == "user"]
    assert positions == [0, len(rendered) // 2]


def test_long_thinking_is_never_rewritten_into_text_under_a_tight_budget():
    long_thinking = "深入推理一下这个问题，" * 4_000  # far beyond the old 20k per-block cap
    history = session_to_msgs(_rows("旧问题", {"type": "thinking", "thinking": long_thinking}))
    items, assembly, rendered = _assemble([*history, request_message(history)], budget=5_000)

    thinking = next(item for item in items if item.kind == KIND_THINKING)
    assert thinking.truncation_policy == POLICY_NEVER and thinking.token_estimate > 5_000
    texts = [b.text for m in rendered for b in m.get_content_blocks() if b.type == "text"]
    assert not any("thinking" in text or "omitted" in text for text in texts)
    # The step did not fit: it left whole, recorded as a budget cut, not a rewrite.
    excluded = {entry["item_id"]: entry["reason"] for entry in assembly.manifest["excluded"]}
    assert excluded[thinking.item_id] == "budget_cut"


def test_keeping_a_tool_call_keeps_the_reasoning_that_issued_it():
    thinking = {"type": "thinking", "thinking": "为什么要查" * 50}
    old = session_to_msgs(_rows("旧问题", thinking, _call("c0"), output="旧结果"))
    context = [*old, request_message(old)]
    step = {KIND_THINKING, KIND_TOOL_CALL, KIND_TOOL_RESULT}
    items, assembly, _ = _assemble(context, budget=200_000)
    assert len({item.unit_id for item in items if item.kind in step}) == 1
    assert step <= {item.kind for item in assembly.included}

    # Under pressure the whole step leaves together; the call never survives alone.
    _, squeezed, _ = _assemble(context, budget=60)
    assert not step & {item.kind for item in squeezed.included}


def test_the_turn_in_progress_is_protected_and_over_budget_is_explicit():
    old = session_to_msgs(_rows("旧问题"))
    live = _live_turn(thinking="很长的推理" * 400, result="很长的结果" * 400)
    _, assembly, rendered = _assemble([*old, request_message(old), live], budget=100)

    kinds = {item.kind for item in assembly.included}
    assert {KIND_USER_INPUT, KIND_TOOL_CALL, KIND_TOOL_RESULT} <= kinds
    assert assembly.over_budget is True and assembly.manifest["protected_units"] == 2
    # Old history was cut; the live turn was neither pruned nor cut.
    assert assembly.cut_units == 2 and assembly.pruned_items == 0
    assert _outputs(rendered) == ["很长的结果" * 400]


def test_old_tool_outputs_are_pruned_before_old_steps_are_cut():
    rows = []
    for i in range(3):
        rows += _rows(f"问题{i}", _call(f"c{i}"), output="R" * 2_000, answer=f"答案{i}")
    history = session_to_msgs(rows)
    context = [*history, request_message(history)]
    _, full, _ = _assemble(context, budget=200_000)

    # Room for everything except one raw output: the oldest is pruned, no step is cut.
    _, pruned, rendered = _assemble(context, budget=full.used_tokens - 400)
    assert pruned.pruned_items == 1 and pruned.cut_units == 0
    outputs = _outputs(rendered)
    assert "pruned" in outputs[0] and outputs[1:] == ["R" * 2_000] * 2

    # Room for only the newest turn: steps are cut from the oldest end, contiguously.
    _, cut, _ = _assemble(context, budget=120)
    assert cut.cut_units > 0
    assert not any(item.item_id.startswith("message:0:") for item in cut.included)
    assert {entry["reason"] for entry in cut.manifest["excluded"]} == {"budget_cut"}
    positions = [int(entry["item_id"].split(":")[1]) for entry in cut.manifest["excluded"]]
    assert positions == sorted(positions)


@pytest.mark.asyncio
async def test_switching_providers_never_forwards_the_old_signature():
    thinking = ThinkingBlock(type="thinking", thinking="思考", signature="anthropic-sig")
    step = record_assistant_step(
        [thinking, TextBlock(type="text", text="答")],
        provider="anthropic",
        model="claude",
        protocol="anthropic_messages",
    )
    rows = await ReasoningEchoChatFormatter().format(session_to_msgs(replay_rows([step])))
    assert rows[0]["reasoning_content"] == "思考"
    assert "anthropic-sig" not in str(rows) and "signature" not in rows[0]
