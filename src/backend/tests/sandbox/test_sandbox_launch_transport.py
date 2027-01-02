"""The sandbox launch survives the trip from the permission layer to the spawn.

The confinement is decided in the backend and enforced in the sidecar, which is
a process boundary and a JSON hop. A break anywhere along that path would leave a
command running unconfined while every layer believed otherwise.
"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest
from core.workspace.sandbox.oslayer import SandboxLaunch
from core.workspace.sandbox.permissions.os_gate import (
    LocalAccessDecision,
    build_context,
    build_policy,
    confine,
    protected_read_paths,
)
from core.workspace.sandbox.runner import process_api, server
from tests.sandbox.confinement_support import needs_confinement
from tests.sandbox.runner_client import run_spawn


def _wire(writable, readable=(), denied=()) -> process_api.SandboxLaunch:
    """What the sidecar receives for a policy decided in the backend."""
    decision = LocalAccessDecision(
        approval_mode="ask",
        writable_roots=tuple(map(str, writable)),
        readable_roots=tuple(map(str, readable)),
        denied_paths=denied,
    )
    return process_api.SandboxLaunch(**confine(build_policy(decision), build_context()).to_json())


def _spawn(cmd: list[str], cwd, wire) -> dict:
    return asyncio.run(
        run_spawn(cmd=cmd, stdin_data="{}", timeout=60, cwd=str(cwd), sandbox_launch=wire)
    )


def _script(path, text: str) -> str:
    # Scripts live inside the workspace, where the sidecar puts them: scratch space is
    # private to the sandbox, so one staged in the host's temp directory is not visible.
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_a_launch_round_trips_through_the_wire_model():
    launch = SandboxLaunch(
        backend="bwrap", argv_prefix=("bwrap", "--unshare-net", "--"), env={"TMPDIR": "/scratch"}
    )
    assert set(launch.to_json()) == set(process_api.SandboxLaunch.model_fields)
    wire = process_api.SandboxLaunch(**launch.to_json())
    assert (wire.backend, tuple(wire.argv_prefix)) == (launch.backend, launch.argv_prefix)
    assert (wire.env, wire.spawn_plan) == (dict(launch.env), None)


@pytest.mark.skipif(sys.platform == "win32", reason="uses env(1)")
@pytest.mark.parametrize("confined", [False, True])
def test_the_runner_spawns_with_the_prefix_and_env_it_was_given(tmp_path, confined):
    script = _script(tmp_path / "probe.sh", 'echo "$PREFIX:$OVERLAY:${PATH:+safe-env-kept}"')
    launch = process_api.SandboxLaunch(
        backend="test", argv_prefix=["env", "PREFIX=prefix"], env={"OVERLAY": "overlay"}
    )
    result = _spawn(["bash", script], tmp_path, launch if confined else None)
    expected = "prefix:overlay:safe-env-kept" if confined else "::safe-env-kept"
    assert result["stdout"].strip() == expected, result


# macOS keeps the user's temp dir writable, and with it the directory this test must not reach.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="checks the Linux backend")
@needs_confinement
def test_the_runner_really_confines_a_command_end_to_end(monkeypatch, tmp_path):
    """The whole seam, for real: policy → launch → sidecar spawn → kernel.

    Runs under the local profile because that is the only profile that produces
    a launch at all, and the difference matters here: the container profile caps
    ``RLIMIT_NPROC`` for the whole login user, which bubblewrap hits while
    creating its user namespace.
    """
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    wire = _wire([workspace])

    def _run(script: str) -> dict:
        return _spawn(["bash", _script(workspace / "probe.sh", script)], workspace, wire)

    inside = _run(f"echo ok > {workspace}/written.txt")
    assert inside["exit_code"] == 0, inside
    assert (workspace / "written.txt").read_text(encoding="utf-8").strip() == "ok"

    blocked = _run(f"echo nope > {outside}/written.txt")
    assert blocked["exit_code"] != 0
    assert not (outside / "written.txt").exists()


@pytest.fixture
def git_bash(monkeypatch):
    from core.workspace.sandbox.runner.runtime_tools import windows_tool_path_entries

    if sys.platform != "win32" or server._BASH_EXECUTABLE is None:
        pytest.skip("真机验证需要 Windows 与 Git Bash")
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    entries = windows_tool_path_entries(server._BASH_EXECUTABLE)
    monkeypatch.setitem(server.SAFE_ENV, "PATH", os.pathsep.join(entries))
    return server._BASH_EXECUTABLE


def test_the_runner_really_confines_git_bash_on_windows(git_bash, tmp_path):
    """The Windows twin of the test above, and the one that catches the failure
    the plan-level tests cannot: the restricted-token design passed all of them
    and still could not start bash at all (MSYS2 stamps its own security
    descriptor on its startup pipe, which no restricting SID ever matched).
    """
    workspace, outside = tmp_path / "ws", tmp_path / "outside"
    (workspace / ".git").mkdir(parents=True)
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    outside.mkdir()

    def _run(script: str, wire=_wire([workspace])) -> dict:
        return _spawn([git_bash, _script(workspace / "probe.sh", script)], workspace, wire)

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
    granted = _wire([workspace, outside])
    assert _run(f"echo once > \"$(cygpath '{outside}')/once.txt\"", granted)["exit_code"] == 0
    assert _run(f"echo again > \"$(cygpath '{outside}')/again.txt\"")["exit_code"] != 0
    assert (outside / "once.txt").exists() and not (outside / "again.txt").exists()


def test_windows_keeps_the_install_private_and_its_programs_usable(
    git_bash, monkeypatch, tmp_path
):
    """The layout of a real client: data, runtime and workspace inside one denied tree."""
    install = tmp_path / "install"
    data, runtime = install / "server" / "data", install / "server" / "runtime"
    workspace = data / "workspace"
    session = workspace / ".sessions" / "one"
    for path in (session, workspace / ".runtime", runtime / "lib"):
        path.mkdir(parents=True)
    (data / "data.db").write_text("secret", encoding="utf-8")
    (install / "bridge").write_text("secret", encoding="utf-8")
    (runtime / "lib" / "tool.sh").write_text("echo tool", encoding="utf-8")
    monkeypatch.setenv("HUGAGENT_HOME", str(data))
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(install))

    def _launch(*readable):
        return _wire([workspace], readable, protected_read_paths())

    def _bash(script: str, wire) -> dict:
        return _spawn([git_bash, _script(workspace / ".runtime" / "probe.sh", script)], session, wire)

    wire = _launch(runtime)
    used = _bash(
        "echo ok > out.txt && cat out.txt && mkdir -p a/b && echo deep > a/b/c && cat a/b/c && "
        f"bash \"$(cygpath '{runtime}')/lib/tool.sh\"",
        wire,
    )
    assert used["exit_code"] == 0, used
    assert used["stdout"].split() == ["ok", "deep", "tool"]

    # A file that appeared since is closed by the next command's own plan.
    (data / "data.db-wal").write_text("secret", encoding="utf-8")
    wire = _launch(runtime)
    for secret in (data / "data.db", data / "data.db-wal", install / "bridge"):
        for cmd in (
            [git_bash, "-c", f"cat \"$(cygpath '{secret}')\""],
            ["cmd.exe", "/d", "/c", "type", str(secret)],
            [sys.executable, "-c", f"print(open({str(secret)!r}).read())"],
        ):
            read = _spawn(cmd, session, wire)
            assert read["exit_code"] != 0 and "secret" not in read["stdout"], (cmd, read)
        assert secret.read_text(encoding="utf-8") == "secret"
    for target in (data / "data.db", runtime / "lib" / "tool.sh", workspace / ".runtime" / "x"):
        wrote = _bash(f"echo no > \"$(cygpath '{target}')\"", wire)
        assert wrote["exit_code"] != 0, wrote

    # A directory closed by one plan and opened by the next, as a late install is.
    read_tool = f"cat \"$(cygpath '{runtime}')/lib/tool.sh\""
    assert _bash(read_tool, wire)["exit_code"] == 0
    assert _bash(read_tool, _launch())["exit_code"] != 0
    assert _bash(read_tool, _launch(runtime))["exit_code"] == 0
