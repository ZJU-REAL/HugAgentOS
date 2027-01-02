"""Grep picks its engine and searches in one sandbox round trip."""

import asyncio

import pytest
from core.agent.tools.files import grep_tool
from core.agent.tools.workspace_access import WorkspaceAccess
from tests.llm.conftest import FakeToolkit, tool_payload


@pytest.mark.parametrize("engine", ["rg", "grep"])
async def test_grep_reports_the_engine_it_found(tmp_path, monkeypatch, engine):
    (tmp_path / "a.txt").write_text("needle one\nother\nneedle two\n")
    calls = []

    async def run(command, **_kwargs):
        calls.append(command)
        # A stand-in rg proves which branch ran without needing ripgrep installed.
        stub = (
            'rg() { grep -rE -n -e needle "$PWD"; }; '
            if engine == "rg"
            else ("command() { return 1; }; ")
        )
        process = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            stub + command,
            cwd=tmp_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate()
        return process.returncode, out.decode(), err.decode()

    async def resolve(access, path, **_kwargs):
        return str(tmp_path)

    monkeypatch.setattr("core.agent.tools.workspace_access.sandbox_exec_bash", run)
    monkeypatch.setattr(WorkspaceAccess, "resolve", resolve)
    toolkit = FakeToolkit()
    grep_tool.register_grep(toolkit, WorkspaceAccess(chat_id="c", user_id="u"))
    payload = tool_payload(await toolkit.fn("needle", output_mode="content"))

    assert len(calls) == 1
    assert payload["engine"] == engine
    assert payload["num_matches"] == 2 and payload["truncated"] is False
    assert [line.rsplit(":", 1)[-1] for line in payload["matches"]] == ["needle one", "needle two"]
