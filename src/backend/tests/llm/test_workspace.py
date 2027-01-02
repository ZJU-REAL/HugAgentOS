"""Per-run workspace state used by pin_to_workspace."""

import asyncio
import contextvars

from agentscope.tool import Toolkit
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.loop import pinned_files as workspace
from core.agent.tools.sandbox.pin_tool import register_pin_to_workspace
from tests.llm.conftest import tool_payload
from tests.db_support import memory_engine, session_factory, share_factory


def test_pins_are_unique_named_and_activate_only_when_marked():
    workspace.init_state()
    assert workspace.is_active() is False and workspace.get_pinned() == []
    workspace.mark_active()  # active without pins: the chat replaces its artifacts with []
    assert workspace.is_active() is True and workspace.get_pinned() == []

    assert workspace.pin("f1", name="a.docx", url="/files/f1") is True
    for rejected in ("f1", "", "   "):
        assert workspace.pin(rejected, name="a.docx") is False
    assert workspace.pin("f2", name="b.xlsx") is True
    assert workspace.get_pinned_file_ids() == ["f1", "f2"]
    first = workspace.get_pinned()[0]
    assert first["name"] == "a.docx" and "mime_type" not in first  # None values are stripped


def test_agent_pinned_only_set_by_the_agents_own_pin():
    workspace.init_state()
    workspace.pin("auto", name="notes.md")  # Write auto-pin / sub-agent / finish fallback
    assert workspace.agent_pinned() is False
    workspace.pin("auto", name="notes.md", by_agent=True)  # agent re-pins an auto-pinned file
    assert workspace.agent_pinned() is True and workspace.get_pinned_file_ids() == ["auto"]


def test_scope_restores_outer_state():
    workspace.init_state()
    workspace.pin("outer")
    with workspace.scope():
        assert workspace.get_pinned_file_ids() == []
        workspace.pin("inner")
        assert workspace.get_pinned_file_ids() == ["inner"]
    assert workspace.get_pinned_file_ids() == ["outer"]


async def test_pin_to_workspace_tool_accepts_list(monkeypatch):
    store = {"fid_a": {"name": "a.docx", "size": 100}, "fid_b": {"name": "b.xlsx", "size": 200}}
    monkeypatch.setattr("core.workspace.files.artifacts.lookup.get_artifact", store.get)
    share_factory(monkeypatch, session_factory(memory_engine()))
    workspace.init_state()
    tools = ToolAssembly()
    register_pin_to_workspace(tools)
    [schema] = await Toolkit(tools=list(tools)).get_tool_schemas()
    parameter = schema["function"]["parameters"]["properties"]["file_ids"]
    assert parameter["type"] == "array" and parameter["items"]["type"] == "string"

    [pin] = [tool._func for tool in tools]
    result = tool_payload(await pin(file_ids=["fid_a", "fid_b", "fid_a", "missing"]))
    assert result["ok"] is True and result["pinned_count"] == 2
    assert {p["file_id"] for p in result["pinned"]} == {"fid_a", "fid_b"}
    assert [f["file_id"] for f in result["failed"]] == ["missing"]
    assert workspace.get_pinned_file_ids() == ["fid_a", "fid_b"]


async def test_state_isolated_per_async_context():
    async def session(file_id: str) -> list[str]:
        workspace.init_state()
        await asyncio.sleep(0)  # let the other session interleave
        workspace.pin(file_id)
        await asyncio.sleep(0)
        return workspace.get_pinned_file_ids()

    assert await asyncio.gather(session("fa"), session("fb")) == [["fa"], ["fb"]]


def test_a_pin_from_outside_the_run_context_lands_nowhere():
    """产物区只能由这一轮上下文里的 ``pin_to_workspace`` 填。

    真实故障：登记器在自己的任务里按 chat_id 反查工作区状态挂文件卡片，而「我的空间」是用户级
    目录、每个会话的沙箱都挂着它，于是会话 B 写的 csv 被挂进了会话 A 的产物区。
    """
    workspace.init_state()
    # 一份空的 ContextVar 上下文 = 登记器那种"不属于任何一轮"的执行环境。
    assert contextvars.Context().run(workspace.pin, "f9") is False
    assert workspace.get_pinned_file_ids() == []
