"""Hook stages cost only what their hooks read, and leave untouched context objects alone.

Pinned properties:
- a stage with no registered hook builds no payload (no ``model_dump`` of prompt or tools);
- a deferred payload field is built at most once, only when a hook reads it, and is
  shared by every patched successor;
- a patch replaces only its own fields and records them in ``patched_fields``;
- the reasoning stage never serializes the context for the production hook set, and the
  context keeps every ``Msg`` object; a hook that rewrites the context rebuilds only the
  messages it changed;
- event payloads are frozen once and shared, immutable leaves are never copied;
- the inventory is frozen once assembly seals the bus;
- the job-ledger reminder reads the ledger with a constant number of queries (its quiet
  state is pinned in ``test_job_ledger_signal``);
- tool admission builds the raw input and ontology payloads only for a hook that reads
  them, and writes the ontology runtime back only when a hook patched it.
"""
import json
from types import SimpleNamespace

import pytest
from agentscope.message import Msg, TextBlock, ToolCallBlock

from core.harness.events import Event, EventSink, freeze_value, thaw_value
from core.harness.hooks import (
    Decision,
    Deferred,
    HookBus,
    HookContractError,
    HookSpec,
    HookStage,
    Invocation,
)
from core.llm.context.reasoning_hooks import iteration_budget_hook
from core.llm.context.rendering import next_context_sequence
from core.llm.context.workspace_hooks import plan_hooks, workspace_pin_hooks
from core.llm.runtime.agentscope_hook_adapter import AgentScopeHookAdapter
from core.llm.runtime.context_hook_adapter import append_hook_context, context_tool_calls


class _Counted:
    """A framework object whose serialization is counted."""

    calls = 0

    def __init__(self, payload):
        self.payload = payload

    def model_dump(self, mode="python"):
        type(self).calls += 1
        return self.payload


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
async def test_model_stage_without_hooks_builds_no_payload():
    _Counted.calls = 0
    adapter = _production_adapter()
    agent = _agent([])

    async def handler(**kwargs):
        return SimpleNamespace(content=None, is_last=True)

    await adapter.on_model_call(agent, {
        "messages": [_Counted({"role": "user", "content": "hi"})],
        "tools": [_Counted({"name": "tool"})],
        "tool_choice": None,
        "current_model": SimpleNamespace(model="m"),
    }, handler)
    assert _Counted.calls == 0


@pytest.mark.asyncio
async def test_model_stage_with_a_hook_builds_only_what_it_reads():
    _Counted.calls = 0
    seen = []
    bus = HookBus()
    bus.register(HookSpec("observe", HookStage.AFTER_MODEL,
                          lambda invocation: seen.append(thaw_value(invocation.data["response"]))))
    bus.register(HookSpec("model-name", HookStage.BEFORE_MODEL,
                          lambda invocation: seen.append(invocation.data["model"])))
    bus.seal()
    adapter = AgentScopeHookAdapter(bus)

    async def handler(**kwargs):
        return {"answer": 1}

    await adapter.on_model_call(_agent([]), {
        "messages": [_Counted({"role": "user", "content": "hi"})],
        "tools": [_Counted({"name": "tool"})],
        "current_model": SimpleNamespace(model="m"),
    }, handler)
    assert seen == ["m", {"answer": 1}]
    assert _Counted.calls == 0


def test_deferred_field_is_built_once_when_read_and_shared_by_patches():
    builds = []
    invocation = Invocation.create(run_id="r", stage=HookStage.TRANSFORM_CONTEXT, operation_name="op",
                                   data={"context": Deferred(lambda: builds.append(1) or [{"a": 1}]),
                                         "context_items": []})
    assert "context" in invocation.data and len(invocation.data) == 2
    assert builds == []
    patched = invocation.patched({"context_items": [{"x": 1}]})
    assert builds == []
    assert patched.patched_fields == frozenset({"context_items"})
    first = patched.data["context"]
    assert invocation.data["context"] is first
    assert builds == [1]
    assert thaw_value(first) == [{"a": 1}]


def test_patch_replaces_only_its_fields():
    invocation = Invocation.create(run_id="r", stage=HookStage.TRANSFORM_CONTEXT, operation_name="op",
                                   data={"runtime": {"big": list(range(5))}, "context_items": []})
    runtime = invocation.data["runtime"]
    patched = invocation.patched({"context_items": [{"x": 1}]}).patched({"tool_choice": {"mode": "none"}})
    assert patched.data["runtime"] is runtime
    assert patched.patched_fields == frozenset({"context_items", "tool_choice"})
    assert invocation.patched_fields == frozenset()
    with pytest.raises(TypeError):
        patched.data["runtime"]["big"] = ()


@pytest.mark.asyncio
async def test_reasoning_keeps_context_objects_and_never_serializes_them(monkeypatch):
    context = _history(40)
    originals = list(context)
    agent = _agent(context)
    dumps = []
    real_dump = Msg.model_dump

    def counted(self, *args, **kwargs):
        dumps.append(self)
        return real_dump(self, *args, **kwargs)

    monkeypatch.setattr(Msg, "model_dump", counted)
    adapter = _production_adapter()
    for _ in range(12):
        await _reason(adapter, agent)
    assert dumps == []
    assert all(a is b for a, b in zip(originals, agent.state.context))
    # The stale-plan clock still runs on the plan call history: after the interval it reminds.
    reminders = [m for m in agent.state.context[len(originals):] if "update_plan" in m.get_text_content()]
    assert len(reminders) == 1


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


def test_tool_call_projection_matches_the_serialized_context():
    context = _history(30)
    plain = [message.model_dump(mode="json") for message in context]
    expected = [{"id": b["id"], "name": b["name"], "input": b["input"]}
                for message in plain for b in message["content"] if b.get("type") == "tool_call"]
    assert context_tool_calls(context) == expected
    assert context_tool_calls(plain) == expected


def test_append_hook_context_allocates_sequences_like_a_rescan():
    agent = _agent(_history(6))
    items = [{"content": f"r{i}", "kind": "reminder", "origin": "harness:test", "trust": "system",
              "priority": 1, "token_budget": 100} for i in range(3)]
    expected = []
    probe = _agent(list(agent.state.context))
    for item in items:
        expected.append(next_context_sequence(probe.state.context))
        append_hook_context(probe, SimpleNamespace(data={"context_items": [item]}))
    appended = append_hook_context(agent, SimpleNamespace(data={"context_items": items}))
    assert [item.created_seq for item in appended] == expected


def test_freeze_shares_immutable_leaves():
    text = "x" * 1000
    frozen = freeze_value({"a": [text, 1, None]})
    assert frozen["a"][0] is text
    assert thaw_value(frozen)["a"][0] is text


@pytest.mark.asyncio
async def test_published_event_is_frozen_once_and_shared():
    seen = []
    sink = EventSink()
    sink.subscribe(seen.append)
    event = Event.create(run_id="r", event_type="t", phase="p", payload={"nested": {"v": 1}})
    published = await sink.publish(event)
    assert published is event and seen[0] is event
    with pytest.raises(TypeError):
        event.payload["nested"]["v"] = 2


def test_sealed_bus_freezes_its_inventory():
    bus = HookBus()
    bus.register(HookSpec("one", HookStage.BEFORE_RUN, lambda invocation: None))
    bus.seal()
    assert bus.has_hooks(HookStage.BEFORE_RUN)
    assert not bus.has_hooks(HookStage.BEFORE_MODEL)
    with pytest.raises(HookContractError, match="sealed"):
        bus.register(HookSpec("late", HookStage.BEFORE_MODEL, lambda invocation: None))


def test_job_ledger_reads_stats_with_constant_queries(memory_sessions):
    from sqlalchemy import event
    from core.db.models import Job, JobItem, UserShadow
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
async def test_tool_result_is_serialized_only_for_hooks_that_read_it(monkeypatch):
    from agentscope.tool._response import ToolResponse
    import core.llm.runtime.agentscope_hook_adapter as hook_adapter

    plained = []
    real_plain = hook_adapter._plain
    monkeypatch.setattr(hook_adapter, "_plain",
                        lambda value: plained.append(type(value).__name__) or real_plain(value))
    response = ToolResponse(content=[TextBlock(type="text", text="done")], state="success")
    bus = HookBus()
    bus.register(HookSpec("ids", HookStage.AFTER_TOOL, lambda invocation: None))
    bus.seal()
    events = await _act(AgentScopeHookAdapter(bus), _agent([]), response)
    assert "ToolResponse" not in plained
    assert events[-1] is response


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


@pytest.mark.asyncio
async def test_tool_admission_builds_and_writes_back_only_what_hooks_touch(monkeypatch):
    from agentscope.tool._response import ToolResponse
    import core.llm.runtime.agentscope_hook_adapter as hook_adapter

    plained = []
    real_plain = hook_adapter._plain
    monkeypatch.setattr(hook_adapter, "_plain", lambda value: plained.append(value) or real_plain(value))
    response = ToolResponse(content=[TextBlock(type="text", text="done")], state="success")
    runtime = {"enabled": False, "packs": []}

    read = []
    bus = HookBus()
    bus.register(HookSpec("args", HookStage.BEFORE_TOOL, lambda invocation: read.append(invocation.data["tool_args"])))
    bus.seal()
    agent = _agent([])
    agent.state.ontology_runtime = runtime
    await _act(AgentScopeHookAdapter(bus), agent, response)
    assert read == [{}]
    assert runtime not in plained and "{}" not in plained
    assert agent.state.ontology_runtime is runtime

    def gate(invocation):
        patched = {**thaw_value(invocation.data["ontology_runtime"]), "enabled": True}
        return Decision.modify({"ontology_runtime": patched})

    bus = HookBus()
    bus.register(HookSpec("gate", HookStage.BEFORE_TOOL, gate, mutable_fields=frozenset({"ontology_runtime"})))
    bus.seal()
    await _act(AgentScopeHookAdapter(bus), agent, response)
    assert agent.state.ontology_runtime == {"enabled": True, "packs": []}
    assert agent.state.ontology_enabled is True
