import asyncio

import core.runs.events.writer as writer
import core.runs.ownership as ownership
import pytest
from agentscope.message import UserMsg
from core.chat.compaction.budget_checkpoint import ContextBudgetJournal, ContextStopCheckpoint
from core.db.models import ChatMessage, ChatRun
from core.llm.context.safety import ContextBudgetExceeded, request_admission_scope
from core.llm.runtime.manifest_agent import ManifestBoundAgent
from core.llm.runtime.state import AgentRuntimeState
from core.llm.tools.ontology_toolkit import OntologyFilteredToolkit
from core.runs import constants as run_constants
from core.runs.journal import RunLeaseLost, durable_run_binding
from tests.llm.test_context_safety import _budget_model as CaptureModel
from tests.orchestration.conftest import accept_chat_run
from tests.orchestration.test_model_steps_pipeline import _result, _run, _step
from tests.orchestration.test_model_steps_pipeline import run_env as run_env


def _patch_budget_journal(monkeypatch, sessions) -> None:
    monkeypatch.setattr(
        "core.chat.compaction.budget_checkpoint.ContextBudgetJournal",
        lambda *args: ContextBudgetJournal(sessions),
    )


def _make_agent(model, name: str = "probe", state=None) -> ManifestBoundAgent:
    kwargs = dict(name=name, system_prompt="rules", model=model, toolkit=OntologyFilteredToolkit())
    if state is not None:
        kwargs["state"] = state
    return ManifestBoundAgent(**kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("swallowed", [False, True])
async def test_budget_stop_saves_checkpoint_and_pauses_worker(run_env, monkeypatch, swallowed):
    _patch_budget_journal(monkeypatch, run_env)
    model = CaptureModel()
    agent = _make_agent(model)

    async def workflow(**kwargs):
        yield _step({"type": "tool_call", "id": "done-tool", "name": "bash", "input": "{}"})
        yield _result("done-tool", "DO-NOT-REPEAT")
        yield {"type": "ai_message", "delta": "saved answer"}
        try:
            await agent.reply(UserMsg(name="user", content="x" * 10000))
        except ContextBudgetExceeded:
            if not swallowed:
                raise
        yield {"type": "meta"}

    run = await _run(workflow, monkeypatch)
    with run_env() as db:
        stored = db.get(ChatRun, run.run_id)
        assert stored.status == "needs_attention"
        stop = stored.recovery_snapshot["context_budget_stop"]
        assert stop["manifest"]["over_budget"] is True and stop["model_context"]
        assert stop["assistant_content"] == "saved answer"
        assert stop["model_steps"][-1]["blocks"][0]["output"] == "DO-NOT-REPEAT"
        row = db.get(ChatMessage, run.message_id)
        assert row.content == "saved answer"
        assert row.model_steps[-1]["blocks"][0]["output"] == "DO-NOT-REPEAT"
    assert model.calls == []


@pytest.mark.asyncio
async def test_checkpoint_failure_never_completes_or_calls_model(run_env, monkeypatch):
    def broken_save(*args):
        raise OSError("checkpoint disk failure")

    monkeypatch.setattr(ContextBudgetJournal, "checkpoint_context", broken_save)
    model = CaptureModel()
    agent = _make_agent(model)

    async def workflow(**kwargs):
        await agent.reply(UserMsg(name="user", content="x" * 10000))
        yield {"type": "meta"}

    run = await _run(workflow, monkeypatch)
    with run_env() as db:
        assert db.get(ChatRun, run.run_id).status == "failed"
    assert model.calls == []


@pytest.mark.asyncio
async def test_stop_latch_blocks_another_agent_in_same_run():
    first, second = CaptureModel(), CaptureModel()
    second.context_size = 100000
    with request_admission_scope():
        for model, text in [(first, "x" * 10000), (second, "small")]:
            with pytest.raises(ContextBudgetExceeded):
                await _make_agent(model).reply(UserMsg(name="user", content=text))
    assert first.calls == second.calls == []


@pytest.mark.asyncio
async def test_unrelated_scope_can_continue():
    model = CaptureModel()
    with request_admission_scope():
        with pytest.raises(ContextBudgetExceeded):
            await _make_agent(model, "large").reply(UserMsg(name="user", content="x" * 10000))
    model.context_size = 100000
    with request_admission_scope():
        await _make_agent(model, "small").reply(UserMsg(name="user", content="small"))
    assert len(model.calls) == 1


def test_checkpoint_preserves_post_steer_assistant_identity():
    checkpoint = ContextStopCheckpoint()
    checkpoint.observe(_step({"type": "text", "text": "old"}))
    checkpoint.observe({"type": "steer_applied", "message_id": "user-steer", "next_assistant_message_id": "new-assistant"})
    checkpoint.observe({"type": "ai_message", "delta": "new"})
    assert (checkpoint.message_id, checkpoint.steps, checkpoint.content) == ("new-assistant", [], "new")


def test_lost_owner_cannot_save_budget_checkpoint(run_env, monkeypatch):
    accept_chat_run(run_env, "budget-run", message_id="budget-msg", recovery_snapshot={"kind": "chat"})
    assert ownership.journal().claim("budget-run", owner="right-owner", lease_seconds=60)
    _patch_budget_journal(monkeypatch, run_env)
    stopped = ContextBudgetExceeded(manifest={"used_tokens": 2, "total_budget": 1}, context=[], summary="")
    with pytest.raises(RunLeaseLost):
        ContextStopCheckpoint().save({"run_id": "budget-run", "journal_owner": "wrong-owner"}, stopped)


@pytest.mark.asyncio
async def test_non_chat_run_saves_and_preserves_budget_pause(run_env, monkeypatch):
    _patch_budget_journal(monkeypatch, run_env)
    model = CaptureModel()
    with pytest.raises(ContextBudgetExceeded):
        async with durable_run_binding(
            user_id="user-1", chat_id="chat-1", kind="personal_agent_task", external_id="probe", session_factory=run_env
        ) as binding:
            agent = _make_agent(model, "personal", AgentRuntimeState(run_id=binding.run_id, journal_owner=binding.owner))
            await agent.reply(UserMsg(name="user", content="x" * 10000))
    with run_env() as db:
        row = db.get(ChatRun, binding.run_id)
        assert row.status == "needs_attention"
        assert row.recovery_snapshot["context_budget_stop"]["model_context"]
    assert model.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped_error", [False, True])
async def test_queued_completed_events_are_drained_before_stop(run_env, monkeypatch, wrapped_error):
    _patch_budget_journal(monkeypatch, run_env)
    model = CaptureModel()
    agent = _make_agent(model, "queued")
    published = []
    original_emit = writer.xadd_event

    async def capture(run_id, offset, event, **kwargs):
        published.append(event)
        return await original_emit(run_id, offset, event, **kwargs)

    monkeypatch.setattr(writer, "xadd_event", capture)

    async def workflow(**kwargs):
        try:
            await asyncio.create_task(agent.reply(UserMsg(name="user", content="x" * 10000)))
        except ContextBudgetExceeded:
            pass
        yield _step({"type": "tool_call", "id": "queued-call", "name": "bash", "input": "{}"})
        yield _result("queued-call", "QUEUED-COMPLETE-RESULT")
        yield {"type": "ai_message", "delta": "queued answer"}
        if wrapped_error:
            raise RuntimeError("wrapped framework failure")
        yield {"type": "meta"}

    run = await _run(workflow, monkeypatch)
    with run_env() as db:
        stored = db.get(ChatRun, run.run_id)
        stop = stored.recovery_snapshot["context_budget_stop"]
        assert stored.status == "needs_attention"
        assert stop["model_steps"][-1]["blocks"][0]["output"] == "QUEUED-COMPLETE-RESULT"
        assert stop["assistant_content"] == "queued answer"
        assert db.get(ChatMessage, run.message_id).content == "queued answer"
    assert any(event.get("type") == "error" for event in published)
    assert any(event.get("type") == run_constants.TERMINAL_TYPE for event in published)
    assert not any(event.get("type") == "meta" for event in published)
    assert model.calls == []


@pytest.mark.asyncio
async def test_non_chat_checkpoint_uses_actual_reply_and_completed_output(run_env, monkeypatch):
    from personal_agent.tasks.task_threads import StreamRecord

    _patch_budget_journal(monkeypatch, run_env)
    model = CaptureModel()
    with pytest.raises(ContextBudgetExceeded):
        async with durable_run_binding(
            user_id="user-1", chat_id="chat-1", kind="personal_agent_task", external_id="actual-reply", session_factory=run_env
        ) as binding:
            def persist_output():
                record = StreamRecord()
                record.take("model_step", _step({"type": "tool_call", "id": "done", "name": "bash", "input": "{}"})["step"])
                record.take("model_step", _result("done", "PERSONAL-RESULT")["step"])
                record.take("text_delta", "PERSONAL-ANSWER")
                with run_env() as db:
                    row = ChatMessage(message_id="real-personal-reply", chat_id="chat-1", role="assistant", content="")
                    db.add(row)
                    db.flush()
                    record.store(row, record.text)
                    db.commit()

            await asyncio.to_thread(persist_output)
            agent = _make_agent(model, "personal", AgentRuntimeState(run_id=binding.run_id, journal_owner=binding.owner))
            await agent.reply(UserMsg(name="user", content="x" * 10000))
    with run_env() as db:
        stop = db.get(ChatRun, binding.run_id).recovery_snapshot["context_budget_stop"]
        assert stop["message_id"] == "real-personal-reply"
        assert stop["model_steps"][-1]["blocks"][0]["output"] == "PERSONAL-RESULT"
        assert stop["assistant_content"] == "PERSONAL-ANSWER"
    assert model.calls == []


def test_budget_stop_stores_the_record_in_its_canonical_shape(run_env):
    """A stop that lands with a call still unanswered stores it answered at its
    boundary, like every other writer, so replay never has to rebuild it."""
    from core.llm.runtime.model_steps import canonical_steps, stored_record

    journal = ownership.journal()
    journal.accept(
        run_id="canon-run",
        message_id="canon-msg",
        chat_id="chat-1",
        user_id="user-1",
        request_payload={"kind": "chat"},
        recovery_snapshot={"kind": "chat"},
    )
    assert journal.claim("canon-run", owner="owner", lease_seconds=60)
    with run_env() as db:
        db.add(ChatMessage(message_id="canon-msg", chat_id="chat-1", role="assistant", content=""))
        db.commit()
    checkpoint = ContextStopCheckpoint()
    checkpoint.observe(_step({"type": "tool_call", "id": "open", "name": "bash", "input": "{}"}))
    checkpoint.observe({"type": "ai_message", "delta": "partial"})
    assert stored_record(checkpoint.steps) != checkpoint.steps
    stopped = ContextBudgetExceeded(
        manifest={"used_tokens": 2, "total_budget": 1}, context=[], summary=""
    )
    ContextBudgetJournal(run_env).checkpoint_context(
        {"run_id": "canon-run", "journal_owner": "owner"}, stopped, checkpoint
    )
    expected = canonical_steps(checkpoint.steps)
    with run_env() as db:
        row = db.get(ChatMessage, "canon-msg")
        assert row.content == "partial"
        assert row.model_steps == expected == stored_record(row.model_steps)
        assert db.get(ChatRun, "canon-run").recovery_snapshot["context_budget_stop"]["model_steps"] == expected


def test_personal_task_record_is_stored_canonical_mid_tool():
    """A task row written while a tool runs is stored with that call answered
    (outcome unknown); once the result arrives it takes the call's place."""
    from core.llm.runtime.model_steps import stored_record
    from personal_agent.tasks.task_threads import StreamRecord

    record = StreamRecord()
    record.take("model_step", _step({"type": "tool_call", "id": "t1", "name": "bash", "input": "{}"})["step"])
    row = ChatMessage(message_id="pa-row", chat_id="chat-1", role="assistant", content="")
    record.store(row, "")
    assert stored_record(row.model_steps) == row.model_steps
    assert row.model_steps[-1]["blocks"][0]["state"] == "interrupted"
    record.take("model_step", _result("t1", "DONE")["step"])
    record.store(row, "")
    assert stored_record(row.model_steps) == row.model_steps
    assert [step["kind"] for step in row.model_steps] == ["assistant", "tool_result"]
    assert row.model_steps[-1]["blocks"][0]["output"] == "DONE"
