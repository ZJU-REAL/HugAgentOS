import asyncio

import core.runs.ownership as ownership
import pytest
from agentscope.message import UserMsg
from core.agent.context.budget.admission import ContextBudgetExceeded, request_admission_scope
from core.agent.loop.manifest_agent import ManifestBoundAgent
from core.agent.loop.state import AgentRuntimeState
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.foundation.db.models import ChatMessage, ChatRun
from core.runs.binding import durable_run_binding
from core.runs.journal.context_stop import ContextBudgetJournal, ContextStopCheckpoint
from core.runs.journal.run_journal import RunLeaseLost
from tests.llm.test_context_safety import _budget_model as CaptureModel
from tests.orchestration.conftest import accept_chat_run
from tests.orchestration.test_model_steps_pipeline import _result, _run, _step
from tests.orchestration.test_model_steps_pipeline import run_env as run_env


def _patch_budget_journal(monkeypatch, sessions) -> None:
    monkeypatch.setattr(
        "core.runs.journal.context_stop.ContextBudgetJournal",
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


def test_lost_owner_cannot_save_budget_checkpoint(run_env, monkeypatch):
    accept_chat_run(
        run_env, "budget-run", message_id="budget-msg", recovery_snapshot={"kind": "chat"}
    )
    assert ownership.journal().claim("budget-run", owner="right-owner", lease_seconds=60)
    _patch_budget_journal(monkeypatch, run_env)
    stopped = ContextBudgetExceeded(
        manifest={"used_tokens": 2, "total_budget": 1}, context=[], summary=""
    )
    with pytest.raises(RunLeaseLost):
        ContextStopCheckpoint().save(
            {"run_id": "budget-run", "journal_owner": "wrong-owner"}, stopped
        )


@pytest.mark.asyncio
async def test_non_chat_checkpoint_uses_actual_reply_and_completed_output(run_env, monkeypatch):
    from personal_agent.tasks.task_threads import StreamRecord

    _patch_budget_journal(monkeypatch, run_env)
    model = CaptureModel()
    with pytest.raises(ContextBudgetExceeded):
        async with durable_run_binding(
            user_id="user-1",
            chat_id="chat-1",
            kind="personal_agent_task",
            external_id="actual-reply",
            session_factory=run_env,
        ) as binding:

            def persist_output():
                record = StreamRecord()
                record.take(
                    "model_step",
                    _step({"type": "tool_call", "id": "done", "name": "bash", "input": "{}"})[
                        "step"
                    ],
                )
                record.take("model_step", _result("done", "PERSONAL-RESULT")["step"])
                record.take("text_delta", "PERSONAL-ANSWER")
                with run_env() as db:
                    row = ChatMessage(
                        message_id="real-personal-reply",
                        chat_id="chat-1",
                        role="assistant",
                        content="",
                    )
                    db.add(row)
                    db.flush()
                    record.store(row, record.text)
                    db.commit()

            await asyncio.to_thread(persist_output)
            agent = _make_agent(
                model,
                "personal",
                AgentRuntimeState(run_id=binding.run_id, journal_owner=binding.owner),
            )
            await agent.reply(UserMsg(name="user", content="x" * 10000))
    with run_env() as db:
        stop = db.get(ChatRun, binding.run_id).recovery_snapshot["context_budget_stop"]
        assert stop["message_id"] == "real-personal-reply"
        assert stop["model_steps"][-1]["blocks"][0]["output"] == "PERSONAL-RESULT"
        assert stop["assistant_content"] == "PERSONAL-ANSWER"
    assert model.calls == []
