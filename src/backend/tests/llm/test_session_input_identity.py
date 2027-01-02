"""Live completion inputs must coexist with replayed history without ID collisions."""

from copy import deepcopy

from core.agent.constants import SESSION_CONTEXT_META_KEY
from core.agent.context.assembler import ContextAssembler
from core.agent.context.messages.adapter import AgentScopeContextAdapter
from core.agent.context.messages.history import dict_to_msg
from core.agent.context.messages.live_input import next_request_sequence, render_session_input
from core.workspace.sandbox.commands.context import completion_context

HISTORY = [{"role": "user", "content": "Generate the requested document"}]


def _wake(row, times=1):
    """Append ``row`` as live input ``times`` times; return the assembled items."""
    original = deepcopy(row)
    messages = [dict_to_msg(item, created_seq=0) for item in HISTORY]
    for _ in range(times):
        seq = next_request_sequence(messages)
        messages.append(render_session_input(row, created_seq=seq))
        items = AgentScopeContextAdapter().items_from_messages(messages)
        assembly = ContextAssembler(total_budget=10000).assemble(items)
        assert len(assembly.included) == len(items) == len({item.item_id for item in items})
        assert items[-1].created_seq == seq + len(messages[-1].content) - 1
    assert row == original
    return items, messages[-1].get_text_content()


def test_command_completion_resumes_beside_original_user_input():
    row = completion_context({"task_id": "cmd_original", "status": "completed", "exit_code": 0})
    (question, completion), text = _wake(row)
    assert question.unit_id != completion.unit_id
    assert (completion.kind, completion.origin, completion.trust) == (
        "reminder",
        "harness:command_completion",
        "system",
    )
    assert "task_id=cmd_original status=completed exit_code=0" in text


def test_sequential_multiblock_wakes_rebase_stale_identity_without_mutation():
    row = {
        "role": "user",
        "content": [{"type": "text", "text": "Completion"}, {"type": "text", "text": "Continue"}],
        SESSION_CONTEXT_META_KEY: {
            "item_id": "session:0:block:0",
            "created_seq": 0,
            "kind": "reminder",
            "origin": "harness:command_completion",
            "trust": "system",
        },
    }
    items, _ = _wake(row, times=2)
    assert [item.kind for item in items[1:]] == ["reminder"] * 4
