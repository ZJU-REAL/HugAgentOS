"""Exercise agent scheduling through a real streamable-HTTP MCP server."""

from agentscope.agent import Agent
from agentscope.message import TextBlock, ToolCallBlock, UserMsg
from agentscope.model import ChatResponse
from agentscope.tool import Toolkit
from tests.llm.conftest import CaptureModel
from tests.llm.mcp_test_support import connected, http_cfg, probe_server


class ThreeCallsModel(CaptureModel):
    async def __call__(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        content = [TextBlock(text="done")]
        if len(self.calls) == 1:
            content = [
                ToolCallBlock(id=f"call-{i}", name="probe", input='{"item": %d}' % i)
                for i in range(3)
            ]
        return ChatResponse(content=content, is_last=True)


async def test_agent_overlaps_real_mcp_requests():
    async with probe_server() as (url, intervals):
        async with connected("parallel-probe", http_cfg(url)) as client:
            # The probe is annotated read-only, so the agent may overlap its calls.
            assert all(tool.is_concurrency_safe for tool in client.tools)
            agent = Agent(
                name="probe-agent",
                system_prompt="Run the probes.",
                model=ThreeCallsModel(),
                toolkit=Toolkit(tools=client.tools),
            )
            result = await agent.reply(UserMsg(name="user", content="Run three probes."))
    assert set(intervals) == {0, 1, 2}
    overlap = min(end for _, end in intervals.values()) - max(
        start for start, _ in intervals.values()
    )
    assert overlap > 0.2, "MCP requests did not execute concurrently"
    assert "done" in str(result)
