"""Hook stages leave untouched context objects alone and read the job ledger in constant queries."""
import json
from types import SimpleNamespace

import pytest
from agentscope.message import Msg, TextBlock, ToolCallBlock

from core.foundation.harness.events import EventSink, thaw_value
from core.foundation.harness.hooks import Decision, HookBus, HookSpec, HookStage
from core.agent.context.additions.reasoning_hooks import iteration_budget_hook
from core.agent.context.additions.workspace_hooks import plan_hooks, workspace_pin_hooks
from core.agent.loop.hooks.agentscope_hook_adapter import AgentScopeHookAdapter


def _history(n, *, plan_every=4):
    messages = []
    for index in range(n):
        if index % plan_every == 1:
            name = "update_plan" if index == 1 else "web_search"
            payload = {"steps": [{"title": "a", "status": "in_progress"}, {"title": "b"}]} if index == 1 else {"q": "x"}
            messages.append(Msg(name="assistant", role="assistant", content=[
                TextBlock(type="text", text=f"step {index}"),
                ToolCallBlock(type="tool_call", id=f"c{index}", name=name, input=json.dumps(payload)),
            ]))
        else:
            messages.append(Msg(name="user", role="user", content=[TextBlock(type="text", text=f"m{index}")]))
    return messages


def _agent(context):
    state = SimpleNamespace(context=context, chat_id="c", user_id="u", run_id="run-cost", cur_iter=1,
                            reply_id="r", pending_model_steps=None)
    return SimpleNamespace(state=state, react_config=SimpleNamespace(max_iters=50))


def _production_adapter(*extra):
    bus = HookBus(event_sink=EventSink())
    bus.register(iteration_budget_hook())
    for spec in (*workspace_pin_hooks(allow_finish=True), *plan_hooks(), *extra):
        bus.register(spec)
    bus.seal()
    return AgentScopeHookAdapter(bus)


async def _reason(adapter, agent):
    async def handler(**kwargs):
        if False:
            yield None

    async for _ in adapter.on_reasoning(agent, {"tool_choice": None}, handler):
        pass


@pytest.mark.asyncio
async def test_context_rewrite_rebuilds_only_changed_messages():
    context = _history(8)
    originals = list(context)

    def rewrite_third(invocation):
        messages = thaw_value(invocation.data["context"])
        messages[2]["content"] = [{"type": "text", "text": "pruned"}]
        return Decision.modify({"context": messages})

    adapter = _production_adapter(HookSpec("prune", HookStage.TRANSFORM_CONTEXT, rewrite_third,
                                           priority=900, mutable_fields=frozenset({"context"})))
    agent = _agent(context)
    await _reason(adapter, agent)
    restored = agent.state.context
    assert [a is b for a, b in zip(originals, restored)] == [True, True, False, True, True, True, True, True]
    assert isinstance(restored[2], Msg) and restored[2].get_text_content() == "pruned"


def test_job_ledger_reads_stats_with_constant_queries(memory_sessions):
    from sqlalchemy import event
    from core.foundation.db.models import Job, JobItem, UserShadow
    from core.jobs.reminder_hook import JobLedgerHook

    with memory_sessions() as db:
        db.add(UserShadow(user_id="u", username="u"))
        db.flush()
        for index, (status, items) in enumerate([("running", ["done", "pending", "failed"]),
                                                  ("completed", ["done", "done"]),
                                                  ("completed", ["done", "not_found", "failed"])]):
            db.add(Job(job_id=f"job{index}", user_id="u", chat_id="c", name=f"j{index}", status=status))
            db.flush()
            for key, item_status in enumerate(items):
                db.add(JobItem(job_id=f"job{index}", item_key=str(key), status=item_status))
        db.commit()
        engine = db.get_bind()
    statements = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    lines = JobLedgerHook(chat_id="c", user_id="u")._ledger_lines()
    assert len(statements) == 2
    assert sorted(lines) == sorted([
        "- 作业「j0」（job0，状态 running）：总计 3，已完成 1，查无 0，待办 1，失败 1",
        "- 作业「j2」（job2，状态 completed）：总计 3，已完成 1，查无 1，待办 0，失败 1",
    ])


async def _act(adapter, agent, response):
    from agentscope.message import ToolCallBlock as Call

    async def handler(**kwargs):
        yield response

    events = []
    async for event in adapter.on_acting(agent, {"tool_call": Call(type="tool_call", id="t1", name="lookup",
                                                                    input="{}")}, handler):
        events.append(event)
    return events


@pytest.mark.asyncio
async def test_tool_result_rewrite_still_replaces_the_result():
    from agentscope.tool._response import ToolResponse

    def rewrite(invocation):
        result = thaw_value(invocation.data["tool_result"])
        result["content"] = [{"type": "text", "text": "annotated"}]
        return Decision.modify({"tool_result": result})

    def same(invocation):
        return Decision.modify({"tool_result": thaw_value(invocation.data["tool_result"])})

    response = ToolResponse(content=[TextBlock(type="text", text="done")], state="success")
    bus = HookBus()
    bus.register(HookSpec("same", HookStage.AFTER_TOOL, same, mutable_fields=frozenset({"tool_result"})))
    bus.seal()
    events = await _act(AgentScopeHookAdapter(bus), _agent([]), response)
    assert events[-1] is response

    bus = HookBus()
    bus.register(HookSpec("rewrite", HookStage.AFTER_TOOL, rewrite, mutable_fields=frozenset({"tool_result"})))
    bus.seal()
    events = await _act(AgentScopeHookAdapter(bus), _agent([]), response)
    assert events[-1] is not response
    assert events[-1].content[0].text == "annotated"
