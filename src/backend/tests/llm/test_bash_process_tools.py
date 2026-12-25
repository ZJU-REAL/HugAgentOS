"""Public tool schema and process-session behavior."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.llm.tools.sandbox_tool import register_bash
from tests.llm.command_test_support import command_tool_state  # noqa: F401
from tests.llm.conftest import FakeToolkit, tool_payload


class Toolkit(FakeToolkit):
    @property
    def functions(self):
        return self.tools


async def test_bash_yields_and_write_stdin_waits_on_same_owned_process(
    monkeypatch, command_tool_state
):
    started = {"status": "running", "session_id": "p1", "stdout": "first", "exit_code": None}
    ended = {"status": "exited", "session_id": None, "stdout": "second", "exit_code": 7}
    provider = SimpleNamespace(
        name="script_runner",
        touch_session=AsyncMock(),
        runs_on_host=False,
        start_process=AsyncMock(return_value={**started, "stderr": ""}),
        write_stdin=AsyncMock(return_value={**ended, "stderr": ""}),
    )
    monkeypatch.setenv("SANDBOX_TOOLS_ENABLED", "true")
    monkeypatch.setattr("core.config.local_mode.local_mode_enabled", lambda: False)
    monkeypatch.setattr("core.sandbox.get_sandbox_provider", lambda: provider)
    toolkit = FakeToolkit()
    register_bash(toolkit, loader=None, chat_id="chat-1", user_id="user-1")
    bash, write_stdin = toolkit.tools["Bash"], toolkit.tools["write_stdin"]
    first = tool_payload(await bash("long-command", yield_time_ms=250))
    assert first["session_id"].startswith("cmd_")
    provider.start_process.assert_awaited_once()
    request = provider.start_process.call_args.args[0]
    assert request.timeout is None and request.session_id == "chat-1"
    second = tool_payload(await write_stdin(first["session_id"], yield_time_ms=1000))
    assert (second["stdout"], second["exit_code"]) == ("second", 7)
    assert provider.write_stdin.call_args.kwargs["sandbox_session_id"] == "chat-1"


async def test_registered_schemas_expose_the_process_tool_contract(monkeypatch):
    from agentscope.tool import Toolkit as AgentToolkit
    from core.llm.factory.tools.definitions import ToolAssembly

    monkeypatch.setenv("SANDBOX_TOOLS_ENABLED", "true")
    tools = ToolAssembly()
    register_bash(tools, loader=None, chat_id="schema-test")
    schemas = {
        s["function"]["name"]: s["function"]["parameters"]
        for s in await AgentToolkit(tools=list(tools)).get_tool_schemas()
    }
    assert set(schemas) == {"Bash", "write_stdin", "background_process", "list_processes"}
    bash, stdin = schemas["Bash"]["properties"], schemas["write_stdin"]["properties"]
    assert bash["run_in_background"]["default"] is False
    assert bash["yield_time_ms"]["default"] == 60000
    assert "timeout" not in schemas["Bash"]["required"]
    assert (stdin["yield_time_ms"]["default"], stdin["chars"]["default"]) == (0, "")
    assert schemas["write_stdin"]["required"] == ["session_id"]
