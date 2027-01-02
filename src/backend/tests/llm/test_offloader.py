"""Offloaded results remain readable in the same tool workspace."""

import asyncio
import base64
import ntpath
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from agentscope.agent import ContextConfig
from agentscope.message import Msg, TextBlock, ToolResultBlock, UserMsg
from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import ToolAssembly, function_tool
from core.agent.context import offloader as offloader_module
from core.agent.context.offloader import OffloadError, SandboxOffloader
from core.agent.loop.compacting_agent import CompactingAgent
from core.foundation.config.settings import settings
from core.foundation.harness.registry import core_services
from core.workspace.sandbox.path_rules import resolution
from core.workspace.sandbox.path_rules.paths import session_root
from core.workspace.sandbox.runner import server
from tests.llm.context_test_support import set_compaction
from tests.llm.test_tool_result_images import CaptureModel
from tests.sandbox.runner_client import run_runner


class RunnerFiles:
    """Use the real runner file endpoints and their session boundary."""

    async def put_file(self, session, path, content, user_id=None):
        content_b64 = base64.b64encode(content).decode("ascii")
        await server.put_file(
            server.PutFileRequest(
                session_id=session, user_id=user_id, path=path, content_b64=content_b64
            )
        )

    async def get_file(self, session, path, user_id=None):
        result = await server.get_file(
            server.GetFileRequest(session_id=session, user_id=user_id, path=path)
        )
        return base64.b64decode(result.content_b64)


def _files(put):
    """Storage whose writes run ``put(session, path, content, user_id)``."""

    async def put_file(session, path, content, user_id=None):
        result = put(session, path, content, user_id)
        return await result if asyncio.iscoroutine(result) else result

    return SimpleNamespace(put_file=put_file)


def _fail(error):
    def put(*args):
        raise error

    return _files(put)


def _result(text="data", call_id="call-1"):
    return ToolResultBlock(id=call_id, name="bash", output=[TextBlock(text=text)])


def _use_provider(monkeypatch, provider, root, *, local):
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: local)
    sandbox = replace(settings.sandbox, provider=provider)
    monkeypatch.setattr(
        "core.foundation.config.settings.settings", replace(settings, sandbox=sandbox)
    )
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", root)


@pytest.fixture(params=["local", "cloud"])
def runner_workspace(request, tmp_path, monkeypatch):
    root = tmp_path / "工作区 with spaces"
    local = request.param == "local"
    monkeypatch.setenv("DEPLOY_PROFILE", "local" if local else "docker")
    _use_provider(monkeypatch, "script_runner", str(root), local=local)
    return root


async def _model_view_of_long_logs(files, text, *, streaming=False):
    """Run a turn whose tool prints ``text``; return the tool result the model receives."""

    async def logs():
        """Read diagnostic logs."""
        return ToolChunk(content=[TextBlock(text=text)])

    collector = ToolAssembly()
    collector.append(function_tool(logs))
    model = CaptureModel("logs", {})
    agent = CompactingAgent(
        name="agent",
        system_prompt="Inspect logs.",
        model=model,
        toolkit=Toolkit(tools=list(collector)),
        context_config=ContextConfig(tool_result_limit=100),
        offloader=SandboxOffloader(files, "chat-a", user_id="u1"),
    )
    prompt = UserMsg(name="user", content="Inspect logs.")
    if streaming:
        async for _ in agent.reply_stream(prompt):
            pass
    else:
        await agent.reply(prompt)
    assert len(model.calls) == 2
    result = next(m["content"] for m in model.calls[-1] if m["role"] == "tool")
    assert len(result) < 2_000
    return result


@pytest.mark.asyncio
async def test_offload_is_readable_only_in_its_own_session(runner_workspace):
    storage = RunnerFiles()
    text = "完整输出\n带中文的结果\n"
    path = await SandboxOffloader(storage, "chat-a").offload_tool_result("agent", _result(text))

    assert Path(path).parent == server._session_workspace("chat-a") / ".offload"
    assert await storage.get_file("chat-a", path) == text.encode("utf-8")
    assert resolution.to_physical_path(path, None, session_id="chat-a") == path
    with pytest.raises(server.HTTPException):
        await storage.get_file("chat-b", path)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_failed_offload_is_not_presented_as_a_file(runner_workspace, streaming):
    result = await _model_view_of_long_logs(
        _fail(PermissionError("test-denied")), "log line " * 20_000, streaming=streaming
    )
    assert "<<<TRUNCATED>>>" in result and "未保存" in result
    for leaked in ("file in", ".offload/", "test-denied"):
        assert leaked not in result


@pytest.mark.asyncio
async def test_full_output_can_be_read_from_the_path_seen_by_model(runner_workspace):
    text = 'BEGIN\n{"数据": "' + "line " * 30_000 + '"}\nEND'
    result = await _model_view_of_long_logs(RunnerFiles(), text)
    path = re.search(r"完整工具输出已保存到文件：(.+?)。", result).group(1)
    # Read through the execution service: same cwd, same physical file.
    execution = await run_runner(
        server.ProcessRequest(
            session_id="chat-a",
            user_id="u1",
            language="python",
            script_name="verify.py",
            script_content=f"from pathlib import Path; print(Path({path!r}).read_text())",
        )
    )
    assert execution.exit_code == 0, execution.stderr
    assert execution.stdout.strip() == text


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_context_compaction_survives_offload_failure(monkeypatch, runner_workspace, enabled):
    async def compact(chat_id, history):
        return [{"role": "user", "content": "SUMMARY"}]

    set_compaction(monkeypatch, enabled=enabled)
    monkeypatch.setattr(core_services, "run_mid_turn_compaction", compact)
    model = CaptureModel()
    model.context_size = 1_000
    agent = CompactingAgent(
        name="agent",
        system_prompt="Summarize.",
        model=model,
        toolkit=Toolkit(),
        offloader=SandboxOffloader(_fail(OSError("test-disk-full")), "chat-a"),
    )
    agent._jx_trigger_ratio = 0.8
    agent.state.context = [
        Msg(name="user", role="user", content=[TextBlock(text="old " * 10_000)]),
        Msg(name="agent", role="assistant", content=[TextBlock(text="previous answer")]),
    ]
    await agent.compress_context()

    visible = agent.state.summary + " ".join(m.get_text_content() for m in agent.state.context)
    assert ("SUMMARY" in visible) is ("未保存" in visible) is enabled
    assert ("old " * 100 in visible) is ("previous answer" in visible) is not enabled
    assert "offloaded to" not in visible and "test-disk-full" not in visible


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider,directory",
    [
        ("script_runner", "/workspace/.sessions/"),
        ("opensandbox", "/workspace/.offload/"),
        ("cube", "/workspace/.offload/"),
    ],
)
async def test_cloud_paths_use_provider_workspace(monkeypatch, provider, directory):
    _use_provider(monkeypatch, provider, "/workspace", local=False)
    writes = []
    offloader = SandboxOffloader(_files(lambda *a: writes.append(a)), "chat-a", user_id="u1")
    path = await offloader.offload_tool_result("different-agent-session", _result())
    assert path.startswith(directory)
    assert resolution.to_physical_path(path, "u1", session_id="chat-a") == path
    assert writes == [("chat-a", path, b"data", "u1")]


@pytest.mark.asyncio
@pytest.mark.parametrize("root", [r"C:\Users\Test\工作区 with spaces", r"\\host\share\workspace"])
async def test_windows_offload_path_is_in_session_workspace(monkeypatch, root):
    _use_provider(monkeypatch, "script_runner", root, local=True)
    writes = []
    offloader = SandboxOffloader(_files(lambda *a: writes.append(a)), "chat-a")
    # Never turn provider-controlled IDs into Windows filenames.
    path = await offloader.offload_tool_result("agent", _result(call_id="../bad\\name:<tag>"))
    assert ntpath.dirname(path) == ntpath.join(session_root(root, "chat-a"), ".offload")
    assert ntpath.basename(path).startswith("tool_")
    assert [write[1] for write in writes] == [path]


@pytest.mark.asyncio
async def test_concurrent_results_and_context_do_not_overwrite(runner_workspace):
    files = RunnerFiles()
    offloader = SandboxOffloader(files, "chat-a")
    paths = await asyncio.gather(
        *(offloader.offload_tool_result("agent", _result(value)) for value in ("first", "second"))
    )
    assert [await files.get_file("chat-a", path) for path in paths] == [b"first", b"second"]
    path = await offloader.offload_context("agent", [UserMsg(name="user", content="history")])
    assert Path(path).parent == Path(paths[0]).parent
    assert await files.get_file("chat-a", path) == b"[user] history"


@pytest.mark.asyncio
async def test_offload_timeout_is_bounded_and_cancellation_propagates(
    monkeypatch, runner_workspace
):
    monkeypatch.setattr(offloader_module, "_WRITE_TIMEOUT_SEC", 0.01)
    cancelled = asyncio.Event()

    async def hang(*args):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    with pytest.raises(OffloadError):
        offloader = SandboxOffloader(_files(hang), "chat-a")
        await asyncio.wait_for(offloader.offload_tool_result("agent", _result()), timeout=1)
    assert cancelled.is_set()

    with pytest.raises(asyncio.CancelledError):
        offloader = SandboxOffloader(_fail(asyncio.CancelledError()), "chat-a")
        await offloader.offload_tool_result("agent", _result())


@pytest.mark.asyncio
@pytest.mark.parametrize("session", [None, ""])
async def test_no_file_is_published_without_a_persistent_workspace(session):
    files = _files(lambda *args: pytest.fail("must not write to a shared or ephemeral root"))
    with pytest.raises(OffloadError):
        await SandboxOffloader(files, session).offload_tool_result("sdk-session", _result())
