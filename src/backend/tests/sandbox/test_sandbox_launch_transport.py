"""The sandbox launch survives the trip from the permission layer to the spawn.

The confinement is decided in the backend and enforced in the sidecar, which is
a process boundary and a JSON hop. Everything here guards that seam: the two
definitions of the launch agree, the provider actually sends it, and the runner
applies it to the argv and environment it spawns with — a break anywhere along
that path would leave a command running unconfined while every layer believed
otherwise.
"""

from __future__ import annotations
from tests.sandbox.runner_client import run_spawn

import asyncio
import dataclasses
import os
import shutil
import sys

import pytest
from core.sandbox.permissions.os_gate import LocalAccessDecision
from core.sandbox.permissions.os_gate import build_context
from core.sandbox.permissions.os_gate import build_policy
from core.sandbox.permissions.os_gate import confine
from core.sandbox.permissions.os_gate import protected_read_paths
from core.sandbox.oslayer import SandboxLaunch
from core.sandbox.protocol import ProcessRequest
from core.sandbox.runner import process_api, server


def test_both_ends_describe_the_same_launch():
    backend_fields = {field.name for field in dataclasses.fields(SandboxLaunch)}
    assert backend_fields == set(server.SandboxLaunch.model_fields)


def test_a_launch_round_trips_through_the_wire_model():
    launch = SandboxLaunch(
        backend="bwrap", argv_prefix=("bwrap", "--unshare-net", "--"), env={"TMPDIR": "/scratch"}
    )
    wire = server.SandboxLaunch(**launch.to_json())

    assert wire.backend == launch.backend
    assert tuple(wire.argv_prefix) == launch.argv_prefix
    assert wire.env == dict(launch.env)
    assert wire.spawn_plan is None


def test_the_provider_sends_the_launch_to_the_sidecar(monkeypatch):
    from core.sandbox.providers.script_runner.provider import ScriptRunnerProvider

    captured: dict = {}

    class _Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"stdout": "", "stderr": "", "exit_code": 0, "execution_time_ms": 1, "files": []}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def post(self, url, json):
            captured["url"] = url
            captured["body"] = json
            return _Response()

    monkeypatch.setattr(
        "core.sandbox.providers.script_runner.provider.httpx.AsyncClient", lambda **_: _Client()
    )
    monkeypatch.setattr(
        "core.sandbox.providers.script_runner.provider._refresh_skill_view", lambda *_args, **_kw: None
    )

    launch = SandboxLaunch(backend="bwrap", argv_prefix=("bwrap", "--"), env={"A": "B"})
    asyncio.run(
        ScriptRunnerProvider().start_process(
            ProcessRequest(
                script_content="ls",
                script_name="_bash.sh",
                language="bash",
                session_id="chat-1",
                sandbox_launch=launch,
            )
        )
    )

    assert captured["body"]["sandbox_launch"] == launch.to_json()


def test_no_launch_is_sent_as_null():
    request = ProcessRequest(
        script_content="ls", script_name="_bash.sh", language="bash", session_id="chat-1"
    )
    assert request.sandbox_launch is None


@pytest.mark.parametrize("launch", [None, server.SandboxLaunch(backend="test")])
def test_the_runner_spawns_with_the_prefix_and_env_it_was_given(monkeypatch, tmp_path, launch):
    captured: dict = {}

    class _Process:
        returncode = 0

        async def wait(self):
            return 0

    async def _fake_exec(*cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["env"] = kwargs["env"]
        return _Process()

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(server.asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(process_api, "terminate_process_group", _noop)

    if launch is not None:
        launch = server.SandboxLaunch(
            backend="test", argv_prefix=["sbx", "--flag", "--"], env={"SBX": "1"}
        )

    asyncio.run(
        run_spawn(
            cmd=["bash", "script.sh"],
            stdin_data="{}",
            timeout=5,
            cwd=str(tmp_path),
            sandbox_launch=launch,
        )
    )

    if launch is None:
        assert captured["cmd"] == ["bash", "script.sh"]
        assert "SBX" not in captured["env"]
    else:
        assert captured["cmd"] == ["sbx", "--flag", "--", "bash", "script.sh"]
        assert captured["env"]["SBX"] == "1"
        # The overlay adds to the runner's safe environment rather than replacing it.
        assert set(server.SAFE_ENV).issubset(captured["env"])


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("bwrap") is None,
    reason="真机验证需要 Linux 与 bubblewrap",
)
def test_the_runner_really_confines_a_command_end_to_end(monkeypatch, tmp_path):
    """The whole seam, for real: policy → launch → sidecar spawn → kernel.

    Everything else here checks that the pieces line up. This one runs an actual
    command through the actual runner and confirms the kernel refused a write
    the policy did not grant — the only assertion that would still catch a
    sandbox that lines up perfectly and confines nothing.

    Runs under the local profile because that is the only profile that produces
    a launch at all, and the difference matters here: the container profile caps
    ``RLIMIT_NPROC`` for the whole login user, which bubblewrap hits while
    creating its user namespace.
    """
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()

    launch = confine(
        build_policy(LocalAccessDecision(approval_mode="ask", writable_roots=(str(workspace),))),
        build_context(),
    )
    wire = server.SandboxLaunch(**launch.to_json())

    def _run(script: str) -> dict:
        # Inside the workspace, exactly where the sidecar puts the script it is
        # about to run: scratch space is private to the sandbox, so a script
        # staged in the host's temp directory would not be visible from inside.
        script_path = workspace / "probe.sh"
        script_path.write_text(script, encoding="utf-8")
        return asyncio.run(
            run_spawn(
                cmd=["bash", str(script_path)],
                stdin_data="{}",
                timeout=30,
                cwd=str(workspace),
                sandbox_launch=wire,
            )
        )

    inside = _run(f"echo ok > {workspace}/written.txt")
    assert inside["exit_code"] == 0, inside
    assert (workspace / "written.txt").read_text(encoding="utf-8").strip() == "ok"

    blocked = _run(f"echo nope > {outside}/written.txt")
    assert blocked["exit_code"] != 0
    assert not (outside / "written.txt").exists()


@pytest.mark.skipif(
    sys.platform != "win32" or server._BASH_EXECUTABLE is None,
    reason="真机验证需要 Windows 与 Git Bash",
)
def test_the_runner_really_confines_git_bash_on_windows(monkeypatch, tmp_path):
    """The Windows twin of the test above, and the one that catches the failure
    the plan-level tests cannot: the restricted-token design passed all of them
    and still could not start bash at all (MSYS2 stamps its own security
    descriptor on its startup pipe, which no restricting SID ever matched).
    """
    from core.sandbox.runner.runtime_tools import windows_tool_path_entries

    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    monkeypatch.setitem(
        server.SAFE_ENV, "PATH", os.pathsep.join(windows_tool_path_entries(server._BASH_EXECUTABLE))
    )
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    (workspace / ".git").mkdir(parents=True)
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    outside.mkdir()

    launch = confine(
        build_policy(LocalAccessDecision(approval_mode="ask", writable_roots=(str(workspace),))),
        build_context(),
    )
    wire = server.SandboxLaunch(**launch.to_json())

    def _run(script: str) -> dict:
        script_path = workspace / "probe.sh"
        script_path.write_text(script, encoding="utf-8")
        return asyncio.run(
            run_spawn(
                cmd=[server._BASH_EXECUTABLE, str(script_path)],
                stdin_data="{}",
                timeout=30,
                cwd=str(workspace),
                sandbox_launch=wire,
            )
        )

    inside = _run(
        "ls . | grep -c . > /dev/null && bash -c 'echo nested' && "
        "echo ok > written.txt && echo t > /tmp/t.txt && cat written.txt"
    )
    assert inside["exit_code"] == 0, inside
    assert inside["stdout"].split() == ["nested", "ok"]

    for target in (f"$(cygpath '{outside}')/written.txt", ".git/written.txt"):
        blocked = _run(f'echo nope > "{target}"')
        assert blocked["exit_code"] != 0, blocked
    assert not (outside / "written.txt").exists()
    assert not (workspace / ".git" / "written.txt").exists()

    # A one-off grant is one-off: the label it needed leaves with the plan.
    granted = confine(
        build_policy(
            LocalAccessDecision(approval_mode="ask", writable_roots=(str(workspace), str(outside)))
        ),
        build_context(),
    )
    wire = server.SandboxLaunch(**granted.to_json())
    assert _run(f"echo once > \"$(cygpath '{outside}')/once.txt\"")["exit_code"] == 0
    wire = server.SandboxLaunch(**launch.to_json())
    assert _run(f"echo again > \"$(cygpath '{outside}')/again.txt\"")["exit_code"] != 0
    assert (outside / "once.txt").exists() and not (outside / "again.txt").exists()


@pytest.mark.skipif(
    sys.platform != "win32" or server._BASH_EXECUTABLE is None,
    reason="真机验证需要 Windows 与 Git Bash",
)
def test_windows_keeps_the_install_private_and_its_programs_usable(monkeypatch, tmp_path):
    """The layout of a real client: data, runtime and workspace inside one denied tree."""
    from core.sandbox.runner.runtime_tools import windows_tool_path_entries

    install = tmp_path / "install"
    data, runtime = install / "server" / "data", install / "server" / "runtime"
    workspace = data / "workspace"
    session = workspace / ".sessions" / "one"
    for path in (session, workspace / ".runtime", runtime / "lib"):
        path.mkdir(parents=True)
    (data / "data.db").write_text("secret", encoding="utf-8")
    (install / "bridge").write_text("secret", encoding="utf-8")
    (runtime / "lib" / "tool.sh").write_text("echo tool", encoding="utf-8")
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    monkeypatch.setenv("HUGAGENT_HOME", str(data))
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(install))
    monkeypatch.setitem(
        server.SAFE_ENV, "PATH", os.pathsep.join(windows_tool_path_entries(server._BASH_EXECUTABLE))
    )

    def _launch(*readable: str) -> server.SandboxLaunch:
        decision = LocalAccessDecision(
            approval_mode="ask",
            writable_roots=(str(workspace),),
            readable_roots=readable,
            denied_paths=protected_read_paths(),
        )
        return server.SandboxLaunch(**confine(build_policy(decision), build_context()).to_json())

    def _run(cmd: list[str], wire: server.SandboxLaunch) -> dict:
        return asyncio.run(
            run_spawn(cmd=cmd, stdin_data="{}", timeout=60, cwd=str(session), sandbox_launch=wire)
        )

    def _bash(script: str, wire: server.SandboxLaunch) -> dict:
        path = workspace / ".runtime" / "probe.sh"
        path.write_text(script, encoding="utf-8")
        return _run([server._BASH_EXECUTABLE, str(path)], wire)

    wire = _launch(str(runtime))
    used = _bash(
        "echo ok > out.txt && cat out.txt && mkdir -p a/b && echo deep > a/b/c && cat a/b/c && "
        f"bash \"$(cygpath '{runtime}')/lib/tool.sh\"",
        wire,
    )
    assert used["exit_code"] == 0, used
    assert used["stdout"].split() == ["ok", "deep", "tool"]

    # A file that appeared since is closed by the next command's own plan.
    (data / "data.db-wal").write_text("secret", encoding="utf-8")
    wire = _launch(str(runtime))
    for secret in (data / "data.db", data / "data.db-wal", install / "bridge"):
        for cmd in (
            [server._BASH_EXECUTABLE, "-c", f"cat \"$(cygpath '{secret}')\""],
            ["cmd.exe", "/d", "/c", "type", str(secret)],
            [sys.executable, "-c", f"print(open({str(secret)!r}).read())"],
        ):
            read = _run(cmd, wire)
            assert read["exit_code"] != 0 and "secret" not in read["stdout"], (cmd, read)
        assert secret.read_text(encoding="utf-8") == "secret"
    for target in (data / "data.db", runtime / "lib" / "tool.sh", workspace / ".runtime" / "x"):
        wrote = _bash(f"echo no > \"$(cygpath '{target}')\"", wire)
        assert wrote["exit_code"] != 0, wrote

    # A directory closed by one plan and opened by the next, as a late install is.
    read_tool = f"cat \"$(cygpath '{runtime}')/lib/tool.sh\""
    assert _bash(read_tool, wire)["exit_code"] == 0
    assert _bash(read_tool, _launch())["exit_code"] != 0
    assert _bash(read_tool, _launch(str(runtime)))["exit_code"] == 0
