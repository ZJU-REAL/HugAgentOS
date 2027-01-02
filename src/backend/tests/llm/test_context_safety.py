from types import SimpleNamespace

import pytest
from agentscope.agent import Agent
from agentscope.message import UserMsg
from core.agent.context.budget.admission import ContextBudgetExceeded, request_admission_scope
from core.agent.loop.compacting_agent import CompactingAgent
from core.agent.loop.state import AgentRuntimeState
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.chat.compaction.history import normalize_rows
from core.foundation.harness.registry import core_services
from tests.llm.conftest import CaptureModel
from tests.llm.context_test_support import set_compaction


def _budget_model() -> CaptureModel:
    return CaptureModel(model="budget-probe", context_size=100, reply_text="ok", record_dict=False)


def _compacting_agent(model, **kwargs) -> CompactingAgent:
    return CompactingAgent(
        name="probe",
        system_prompt="rules",
        model=model,
        toolkit=OntologyFilteredToolkit(),
        **kwargs,
    )


@pytest.mark.parametrize("steps", [None, []])
def test_display_records_cannot_enter_model_history(steps):
    row = SimpleNamespace(
        role="assistant",
        content="answer",
        model_steps=steps,
        thinking=[{"content": "DISPLAY-ONLY-THINKING"}],
        tool_calls=[{"tool_name": "unrecorded", "result": "DISPLAY-ONLY-RESULT"}],
        extra_data={
            "segments": [{"type": "compaction", "progress": {}}, {"type": "future-widget"}]
        },
    )
    assert normalize_rows([row]) == [
        {"role": "assistant", "content": [{"type": "text", "text": "answer"}]}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "empty", "disabled"])
async def test_compaction_failure_cannot_replace_history_with_fake_summary(monkeypatch, failure):
    engine_calls = []

    async def compact(*args, **kwargs):
        engine_calls.append(True)
        if failure == "timeout":
            raise TimeoutError("summary timeout")
        return None

    async def forbidden_framework(*args, **kwargs):
        raise AssertionError("A failed summary must never enter a second compressor")

    monkeypatch.setattr(core_services, "run_compaction", compact)
    monkeypatch.setattr(Agent, "compress_context", forbidden_framework)
    set_compaction(monkeypatch, enabled=failure != "disabled")
    model = _budget_model()
    agent = _compacting_agent(model, state=AgentRuntimeState(chat_id="failure-chat"))
    with pytest.raises(ContextBudgetExceeded):
        await agent.reply(UserMsg(name="user", content="ORIGINAL-CONTEXT-" * 1000))
    assert model.calls == []
    assert agent.state.summary == ""
    assert any("ORIGINAL-CONTEXT-" in message.get_text_content() for message in agent.state.context)
    assert bool(engine_calls) is (failure != "disabled")


@pytest.mark.asyncio
async def test_budget_stop_also_blocks_another_compaction_attempt(monkeypatch):
    calls = []

    async def compact(*args, **kwargs):
        calls.append(True)
        return None

    monkeypatch.setattr(core_services, "run_compaction", compact)
    model = _budget_model()
    agent = _compacting_agent(model)
    with request_admission_scope() as admission:
        admission.stopped = ContextBudgetExceeded(
            manifest={"used_tokens": 2, "total_budget": 1}, context=[], summary=""
        )
        with pytest.raises(ContextBudgetExceeded):
            await agent.compress_context()
    assert calls == []
    assert model.calls == []
