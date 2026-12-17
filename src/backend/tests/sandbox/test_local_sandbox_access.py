"""What a confined desktop command can reach in this install's own directories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from core.sandbox.oslayer import AccessMode
from core.sandbox.permissions import os_gate
from core.sandbox.permissions.dispatch_models import LocalCommandAuthorization
from core.sandbox.runner import desktop_workspace, server

needs_seatbelt = pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"),
    reason="needs macOS sandbox-exec",
)


@pytest.fixture
def install(tmp_path, monkeypatch):
    """A desktop install: data directory, capability store with a runtime, workspace."""
    root = tmp_path.resolve()
    data, caps = root / "data", root / "caps"
    workspace = data / "workspace"
    runtime = caps / "local-server" / "runtime"
    node = caps / "local-server" / "tools" / "node"
    for directory in (workspace / "skills", data / "fonts", runtime / "python/bin", node / "bin"):
        directory.mkdir(parents=True)
    (runtime / "native-tools.json").write_text("{}")
    (runtime / "python/bin/python3").write_text("")
    (node / "bin" / "node").write_text("#!/bin/sh\n")
    (node / "bin" / "node").chmod(0o755)
    (data / "data.db").write_text("SECRET")
    (caps / "bridge.secret").write_text("SECRET")
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    monkeypatch.setenv("HUGAGENT_HOME", str(data))
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(caps))
    monkeypatch.setenv("SANDBOX_SKILLS_DIR", str(workspace / "skills"))
    monkeypatch.setenv("JX_FONT_DIR", str(data / "fonts"))
    monkeypatch.setenv("NODE_PATH", str(node / "node_modules"))
    monkeypatch.setenv("PATH", f"{node / 'bin'}:/usr/bin:/bin")
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.delenv("SITE_TEMPLATE_HOME", raising=False)
    monkeypatch.setenv("HUGAGENT_RELEASES_ROOT", str(runtime))
    monkeypatch.setattr(os_gate, "WORKSPACE", str(workspace))
    return root


def _launch(install, *, writable=True):
    workspace = install / "data" / "workspace"
    session = workspace / ".sessions" / "s"
    session.mkdir(parents=True, exist_ok=True)
    access = os_gate.LocalAccessDecision(
        approval_mode="auto",
        writable_roots=(str(workspace),) if writable else (),
        denied_paths=os_gate.protected_read_paths(),
        writable_scratch=False,
    )
    return LocalCommandAuthorization("x", "auto", access, str(session))


def test_installed_programs_are_readable_and_their_neighbours_are_not(install):
    data, server_root = install / "data", install / "caps" / "local-server"
    denied = (str(data), str(install / "caps"))
    assert set(os_gate.runtime_read_roots(denied)) == {
        str(server_root / "runtime"),
        str(server_root / "tools" / "node"),
        str(server_root / "tools" / "node" / "node_modules"),
        str(data / "fonts"),
    }
    # Nothing outside the hidden directories needs reopening.
    assert os_gate.runtime_read_roots(()) == ()


def test_every_published_release_opens_as_one_directory(install, monkeypatch):
    """Windows labels file by file: the 50,000 files in there must never need a label."""
    releases = install / "caps" / "local-server" / "r"
    (releases / "p" / "old").mkdir(parents=True)
    monkeypatch.setenv("HUGAGENT_RELEASES_ROOT", str(releases))
    assert str(releases) in os_gate.runtime_read_roots(os_gate.protected_read_paths())


def test_a_tool_directory_never_reopens_the_directory_it_protects(install, monkeypatch):
    monkeypatch.setenv("JX_FONT_DIR", str(install / "data"))
    monkeypatch.setenv("NODE_PATH", os.pathsep.join([str(install), "/"]))
    roots = os_gate.runtime_read_roots((str(install / "data"), str(install / "caps")))
    assert not {str(install), str(install / "data"), "/"} & set(roots)


def test_directories_later_commands_run_from_are_read_only(install):
    """They are on the PATH of commands the user lets run unconfined."""
    workspace = install / "data" / "workspace"
    access = os_gate.LocalAccessDecision(approval_mode="auto", writable_roots=(str(workspace),))
    resolved = os_gate.build_policy(access).filesystem.resolve(os_gate.build_context())
    [root] = [r for r in resolved.roots_for(AccessMode.WRITE) if r.root == str(workspace)]
    assert set(root.read_only_subpaths) == {str(workspace / ".runtime"), str(workspace / "skills")}


def test_the_profile_does_not_grow_with_the_number_of_past_runs(install):
    """Seatbelt recompiles it for every command; each run leaves one more view behind."""
    views = install / "caps" / ".capabilities" / "views"
    for number in range(200):
        (views / f"{number:064d}" / "skills").mkdir(parents=True)
    assert os_gate.capability_skill_roots() == (str(views),)


@needs_seatbelt
def test_confined_commands_use_the_install_without_changing_or_reading_the_rest(install):
    workspace = install / "data" / "workspace"
    desktop_workspace.prepare_runtime(str(workspace))
    argv = _launch(install).confine().argv_prefix

    def run(command):
        return subprocess.run([*argv, "/bin/sh", "-c", command], capture_output=True, text=True)

    assert run(f"cat '{install}/caps/local-server/runtime/native-tools.json'").stdout == "{}"
    for secret in (install / "data" / "data.db", install / "caps" / "bridge.secret"):
        assert run(f"cat '{secret}'").stdout == ""
    shim = workspace / ".runtime" / "bin" / "python3"
    original = shim.read_text()
    run(f"echo evil > '{shim}'; mv '{workspace}/.runtime' '{workspace}/r'; touch '{workspace}/skills/evil'")
    assert shim.read_text() == original
    assert os.listdir(workspace / "skills") == []


@needs_seatbelt
def test_a_preset_that_forbids_writing_still_runs_commands(install):
    session = install / "data" / "workspace" / ".sessions" / "s"
    argv = _launch(install, writable=False).confine().argv_prefix
    script = session / "input.txt"
    script.write_text("READABLE")
    command = [*argv, "/bin/sh", "-c", "cat input.txt; echo x > made"]
    ran = subprocess.run(command, cwd=session, capture_output=True, text=True)
    assert ran.stdout == "READABLE"
    assert not (session / "made").exists()


@pytest.fixture
async def runner(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    monkeypatch.setattr("core.sandbox.workspace.paths.WORKSPACE", str(tmp_path))
    monkeypatch.setattr(server, "_AUTH_TOKEN", "")
    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runner") as client:
        yield client
    await server.process_sessions.close_all()


async def _start(runner, script, language="bash", **fields):
    body = {
        "script_content": script,
        "script_name": "x",
        "language": language,
        "session_id": "s",
        "yield_time_ms": 5000,
        **fields,
    }
    return await runner.post("/processes/start", json=body)


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="needs bash")
async def test_a_command_script_is_kept_out_of_the_shared_workspace(runner, tmp_path):
    """Another command in the workspace could rewrite it before the shell reads it."""
    result = (await _start(runner, 'printf %s "$0"')).json()
    script = Path(result["stdout"])
    assert script.parent == tmp_path / ".runtime" / "commands"
    assert not script.exists(), "removed when the command ends"


@pytest.mark.skipif(os.name == "nt", reason="an open file cannot be unlinked on Windows")
async def test_parameters_do_not_stay_on_disk_while_the_command_runs(runner, tmp_path):
    """Plugin workers receive their access token this way."""
    code = (
        "import json, pathlib, sys\n"
        "print(json.load(sys.stdin)['token'], len(list(pathlib.Path('.').rglob('stdin.json'))))"
    )
    result = (await _start(runner, code, "python", params={"token": "t0ken"})).json()
    assert result["stdout"].split() == ["t0ken", "0"], result


async def test_input_files_do_not_follow_a_planted_link(runner, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("ORIGINAL")
    session = Path(server._session_workspace("s", create=True))
    (session / "data.txt").symlink_to(outside)
    response = await _start(runner, "true", input_files={"data.txt": "REPLACED"})
    assert response.status_code == 400
    assert outside.read_text() == "ORIGINAL"


def test_starting_the_runner_clears_scripts_a_crash_left_behind(tmp_path):
    commands = tmp_path / ".runtime" / "commands"
    commands.mkdir(parents=True)
    (commands / "old.sh").write_text("x")
    desktop_workspace.prepare_runtime(str(tmp_path))
    assert list(commands.iterdir()) == []
