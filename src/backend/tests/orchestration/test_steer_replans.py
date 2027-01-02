"""A user steer stops the tool, not the run: a real agent reads it and answers."""
import asyncio

import pytest
from agentscope.message import TextBlock, ToolCallBlock, ToolResultState
from agentscope.model import ChatResponse
from agentscope.permission import PermissionContext, PermissionMode
from agentscope.tool import FunctionTool, Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.loop.manifest_agent import ManifestBoundAgent
from core.agent.loop.state import AgentRuntimeState
from core.agent.loop.streaming.streaming_agent import StreamingAgent
from core.chat.steering import service as chat_steer_service
from core.chat.steering.hook import SteeringHook
from core.chat.steering.queue import SteerQueue
from core.foundation.infra import change_signal
from tests.llm.conftest import CaptureModel
from tests.orchestration.hook_support import durable_adapter
from tests.orchestration.tool_effect_support import effect_env  # noqa: F401

_STEER = "改主意了，直接回答"


class _ToolThenAnswer(CaptureModel):
    """Calls ``Bash`` ``calls`` times in its first reply, then answers."""

    def __init__(self, calls=1, during_first_call=None):
        super().__init__(record_dict=False)
        self._tool_calls = calls
        self._during_first_call = during_first_call

    async def __call__(self, messages, tools=None, **kwargs):
        self.calls.append(str([m.content for m in messages]))
        if len(self.calls) > 1:
            return ChatResponse(content=[TextBlock(text="按新指令回答")], is_last=True)
        if self._during_first_call is not None:
            await self._during_first_call()
        return ChatResponse(is_last=True, content=[
            ToolCallBlock(id=f"call-{i}", name="Bash", input="{}") for i in range(self._tool_calls)
        ])


def _build(sessions, model, bash):
    hook = SteeringHook()
    adapter = durable_adapter(sessions)
    for spec in hook.specs():
        adapter.bus.register(spec)
    adapter.tool_interrupt = hook
    state = AgentRuntimeState(
        run_id="r1", chat_id="chat-1", user_id="user-1", journal_owner="worker",
        permission_context=PermissionContext(mode=PermissionMode.BYPASS),
    )
    agent = ManifestBoundAgent(
        name="steered", system_prompt="rules", model=model, state=state, middlewares=[adapter],
        toolkit=Toolkit(tools=[FunctionTool(bash, name="Bash", description="run a command")]),
    )
    return StreamingAgent(agent, mcp_clients=[])


async def _run(streaming):
    context = {"run_id": "r1", "chat_id": "chat-1", "user_id": "user-1", "journal_owner": "worker"}
    return [item async for item in streaming.stream([{"role": "user", "content": "跑命令"}], context)]


@pytest.fixture
def steer(effect_env, monkeypatch):  # noqa: F811
    sessions, make_run = effect_env
    make_run("r1")
    monkeypatch.setattr(change_signal, "redis_configured", lambda: False)
    monkeypatch.setattr(chat_steer_service, "SessionLocal", sessions)

    async def send():
        await asyncio.to_thread(
            SteerQueue(sessions).accept, target_run_id="r1", chat_id="chat-1",
            user_id="user-1", steer_id="s1", message=_STEER)

    return sessions, send


@pytest.mark.asyncio
@pytest.mark.parametrize("calls", [1, 2])
@pytest.mark.parametrize("when", ["before_tool", "while_running"])
async def test_steered_run_continues_with_the_new_instruction(steer, when, calls):
    sessions, send = steer
    finished = []

    async def bash() -> ToolChunk:
        if when == "while_running":
            await send()
        await asyncio.sleep(30)
        finished.append(True)
        return ToolChunk(content=[TextBlock(text="done")], state=ToolResultState.SUCCESS)

    model = _ToolThenAnswer(calls, during_first_call=send if when == "before_tool" else None)
    events = await asyncio.wait_for(_run(_build(sessions, model, bash)), timeout=15)

    assert not finished
    assert len(model.calls) == 2 and _STEER in model.calls[1]
    kinds = [kind for kind, _ in events]
    results = [payload for kind, payload in events if kind == "tool_result"]
    assert [r["status"] for r in results] == ["interrupted"] * calls
    assert kinds.count("steer_applied") == 1
    assert "按新指令回答" in "".join(p for k, p in events if k == "text_delta")


@pytest.mark.asyncio
async def test_a_tool_cancelled_without_a_steer_still_ends_the_run(steer):
    sessions, _send = steer

    async def bash() -> ToolChunk:
        raise asyncio.CancelledError

    model = _ToolThenAnswer()
    await asyncio.wait_for(_run(_build(sessions, model, bash)), timeout=15)
    assert len(model.calls) == 1
