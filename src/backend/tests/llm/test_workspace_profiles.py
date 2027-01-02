"""Path identities must agree with the selected execution environment."""

import asyncio
import base64
import importlib
import json
import os
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools.workspace_access import WorkspaceAccess
from core.foundation.config.settings import settings
from core.workspace.sandbox.path_rules import resolution as _paths
from core.workspace.sandbox.path_rules.desktop import quote_shell_path
from core.workspace.sandbox.path_rules.paths import session_root
from core.workspace.sandbox.permissions.tickets import PermissionEnforcementError
from core.workspace.sandbox.runner import server
from tests.llm.conftest import (
    FakeToolkit,
    authorized_call,
    make_permission_service,
    tool_payload,
    tool_texts,
)
from tests.sandbox.runner_client import run_runner


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    root = tmp_path / "Application Support" / "张 三"
    root.mkdir(parents=True)
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(root))
    return root


async def _bash(command, cwd):
    pipe = asyncio.subprocess.PIPE
    proc = await asyncio.create_subprocess_exec(
        "bash", "-c", command, cwd=cwd, stdout=pipe, stderr=pipe
    )
    out, err = await proc.communicate()
    return proc.returncode, out.decode(), err.decode()


@pytest.mark.parametrize("provider", ["cube", "opensandbox"])
def test_container_relative_files_use_execution_cwd(monkeypatch, provider):
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", "/workspace")
    selected = replace(settings, sandbox=replace(settings.sandbox, provider=provider))
    monkeypatch.setattr(
        importlib.import_module("core.foundation.config.settings"), "settings", selected
    )
    assert _paths.to_physical_path("foo.txt", "owner", session_id="chat") == "/workspace/foo.txt"


def test_desktop_uses_session_and_keeps_absolute_paths(desktop):
    relative = _paths.to_physical_path("foo.txt", "owner", session_id="chat")
    assert relative == str(Path(session_root(str(desktop), "chat")) / "foo.txt")
    absolute = "/workspace/foo.txt"
    assert _paths.to_physical_path(absolute, "owner", session_id="chat") == absolute


def test_windows_shell_path_preserves_unicode_spaces_and_drive():
    value = r"C:\Users\张 三\工具包\run.py"
    assert shlex.split(quote_shell_path(value)) == ["C:/Users/张 三/工具包/run.py"]


async def test_skill_runtime_hint_runs_in_current_directory_with_spaces(
    desktop, monkeypatch, tmp_path
):
    from core.agent.tools.reading.skill_tool import register_view_text_file

    skill = tmp_path / "技能 Alice's tools"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: example\ndescription: test\n---\nUse {baseDir}.")
    (skill / "run.py").write_text("from pathlib import Path; Path('output.txt').write_text('ok')")
    example = SimpleNamespace(name="example", executable_scripts=[{"name": "run.py"}])
    loader = SimpleNamespace(load_skill_full=lambda _: example, get_skill_source=lambda _: "local")
    toolkit = FakeToolkit()
    register_view_text_file(toolkit, [str(skill)], loader)
    lines = "\n".join(tool_texts(await toolkit.fn(str(skill / "SKILL.md")))).splitlines()
    hint = next(line.strip() for line in lines if line.strip().startswith("Bash(command="))
    command = json.loads(hint[len("Bash(command=") : -1])
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    code, _, stderr = await _bash(command, desktop)
    assert code == 0, stderr
    assert (desktop / "output.txt").read_text() == "ok" and not (skill / "output.txt").exists()
    denied = await toolkit.fn("/workspace/skills/example/SKILL.md")
    assert "Access denied" in str(denied.content)


async def test_desktop_relative_artifact_roundtrip(desktop, monkeypatch, tmp_path):
    from core.agent.tools.sandbox import artifact_tools as sandbox_tool
    from core.workspace.files.artifacts import store
    from core.workspace.files.artifacts.local_reference import authorized_reference
    from features.desktop.local.grants import add_grant

    async def put_file(session_id, path, content, user_id=None):
        encoded = base64.b64encode(content).decode()
        await server.put_file(
            server.PutFileRequest(
                session_id=session_id, path=path, user_id=user_id, content_b64=encoded
            )
        )

    uploaded = base64.b64encode(b"input-data").decode()
    monkeypatch.setattr(
        "core.workspace.sandbox.get_sandbox_provider", lambda: SimpleNamespace(put_file=put_file)
    )
    monkeypatch.setattr(
        "core.agent.tools.sandbox.artifact_tools.resolve_artifact_files",
        lambda files, user: (dict.fromkeys(files, uploaded), None),
    )
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(store, "_STORE_DIR", tmp_path / "artifacts")
    root, other_root = (Path(_paths.workspace_directory(c)) for c in ("chat", "other-chat"))
    for directory in (root, other_root):
        directory.mkdir(parents=True)
    add_grant(str(root))
    tools, run = ToolAssembly(), {"chat_id": "chat", "user_id": "owner"}
    sandbox_tool.register_sandbox_put_artifact(tools, WorkspaceAccess(**run))
    sandbox_tool.register_sandbox_get_artifact(tools, WorkspaceAccess(**run))
    service = make_permission_service(*tools.permission_specs.items(), interactive=False, **run)

    async def invoke(name, **args):
        return tool_payload(await authorized_call(service, tools, name, **args))

    put = await invoke("sandbox_put_artifact", artifact_id="upload", dest_path="input.txt")
    assert put["ok"]
    copy = (
        "from pathlib import Path; Path('output.txt').write_bytes(Path('input.txt').read_bytes())"
    )
    result = await run_runner(
        server.ProcessRequest(
            session_id="chat", language="python", script_name="copy.py", script_content=copy
        )
    )
    assert result.exit_code == 0, result.stderr
    unticketed = next(tool for tool in tools if tool.name == "sandbox_get_artifact")._func
    with pytest.raises(PermissionEnforcementError):
        await unticketed("output.txt")
    exported = await invoke("sandbox_get_artifact", src_path="output.txt")
    reference = authorized_reference(exported["file_id"], "owner")
    assert reference["path"] == str(root / "output.txt")
    assert Path(reference["path"]).read_bytes() == b"input-data"
    assert authorized_reference(exported["file_id"], "other-user") is None

    secret = other_root / "secret.txt"
    secret.write_text("another session")
    (root / "escape.txt").symlink_to(secret)
    for escape in ("../outside.txt", str(secret), "escape.txt"):
        with pytest.raises(PermissionError):
            await invoke("sandbox_get_artifact", src_path=escape)


async def test_job_commands_preserve_paths_with_spaces(desktop, monkeypatch, tmp_path):
    from core.jobs.execution import files as job_files

    monkeypatch.setattr(job_files, "run_bash", lambda command, **kwargs: _bash(command, tmp_path))
    output = Path(_paths.workspace_directory("chat")) / "导出 数据.txt"
    ok, detail = await job_files.write_sandbox_file(
        str(output), "中文 data", session_id="chat", user_id="owner"
    )
    assert ok, detail
    assert output.read_text() == "中文 data"
