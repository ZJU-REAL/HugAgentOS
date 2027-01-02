"""Local bash permission integration: what runs, under which confinement."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from core.agent.tools.sandbox.bash_tool import register_bash
from core.agent.tools.workspace_access import WorkspaceAccess
from core.workspace.sandbox.constants import APPROVAL_ASK, APPROVAL_FULL, FAIL_CLOSED_MODE
from core.workspace.sandbox.oslayer import (
    AccessMode,
    NetworkPolicy,
    SandboxUnavailableError,
    SandboxUnenforceableError,
)
from core.workspace.sandbox.permissions.models import Grant, Policy
from core.workspace.sandbox.permissions.os_gate import LocalAccessDecision
from core.workspace.sandbox.permissions.tickets import (
    LocalCommandAuthorization,
    LocalConfinementUnavailableError,
)
from tests.llm.command_test_support import command_tool_state  # noqa: F401
from tests.llm.conftest import (
    FakeToolkit,
    bound_ticket,
    local_gate_context,
    make_permission_service,
    make_tool_call,
    tool_payload,
)

pytestmark = pytest.mark.usefixtures("command_tool_state")
_CONFINE = "core.workspace.sandbox.permissions.os_gate.confine"


@pytest.fixture
def host(monkeypatch):
    """A host provider recording what it was asked to run."""
    executed = []

    async def start(req, yield_time_ms=10000):
        executed.append(req)
        output = {"stdout": "ok", "stderr": "", "execution_time_ms": 1}
        return {**output, "exit_code": 0, "status": "exited", "session_id": None}

    provider = SimpleNamespace(runs_on_host=True, start_process=start)
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: provider)
    return executed


async def _authorize(command: str, *, interactive=True, approval_mode=APPROVAL_ASK, **runtime):
    service = make_permission_service(
        "Bash", interactive=interactive, approval_mode=approval_mode, **runtime
    )
    return await service.authorize(make_tool_call("Bash", {"command": command}))


async def _bash(command: str, ticket=None) -> dict:
    toolkit = FakeToolkit()
    register_bash(toolkit, WorkspaceAccess(chat_id="chat-1", user_id="user-1"), loader=None)
    with bound_ticket(ticket):
        return tool_payload(await toolkit.fn(command))


async def _run(command: str, *, policy=None, grants=(), **runtime):
    """Authorize and run ``command``; the policy handed to the OS sandbox stops it there."""
    captured = SimpleNamespace(policy=None, writable=[])

    def capture(sandbox, context):
        captured.policy = sandbox
        roots = sandbox.filesystem.resolve(context).roots_for(AccessMode.WRITE)
        captured.writable = [root.root for root in roots]
        raise SandboxUnavailableError("stop after capture")

    with local_gate_context(grants, policy), patch(_CONFINE, new=capture):
        outcome = await _authorize(command, **runtime)
        assert outcome.proceed is True and outcome.ticket.local_command.confined is True
        payload = await _bash(command, outcome.ticket)
    # A command that cannot be confined is refused, whatever the preset.
    assert payload["blocked"] is True and payload["sandbox_unavailable"] is True
    return captured


async def test_noninteractive_confirm_is_rejected_before_execution():
    with local_gate_context():
        outcome = await _authorize("curl https://example.com", interactive=False)
    assert outcome.proceed is False and outcome.payload["status"] == "blocked_non_interactive"


async def test_local_bash_execution_boundary_rejects_missing_ticket(host):
    with local_gate_context():
        payload = await _bash("ls")
    assert payload["blocked"] is True and "授权票据" in payload["error"] and host == []


async def test_the_execution_boundary_forwards_the_launch_and_the_command_verbatim(host):
    with local_gate_context():
        payload = await _bash("ls -la", (await _authorize("ls -la")).ticket)
    assert payload.get("blocked") is None and payload["exit_code"] == 0
    [request] = host
    assert request.script_content == "ls -la" and request.sandbox_launch.argv_prefix


@pytest.mark.parametrize(
    "policy,runtime,network",
    [
        (Policy(danger={"network": "block"}), {}, NetworkPolicy.RESTRICTED),
        (Policy(), {}, NetworkPolicy.ENABLED),
        (Policy(), {"approval_mode": FAIL_CLOSED_MODE}, NetworkPolicy.ENABLED),
        # An unattended run is confined like an interactive one.
        (Policy(), {"interactive": False, "default_allow": True}, NetworkPolicy.ENABLED),
    ],
)
async def test_every_confined_preset_runs_under_the_os_policy(host, policy, runtime, network):
    captured = await _run("ls -la", policy=policy, **runtime)
    assert captured.policy.network is network and host == []


async def test_approved_copy_only_adds_destination_to_one_shot_write_set(host, tmp_path):
    source_dir, destination_dir = tmp_path / "source", tmp_path / "destination"
    source_dir.mkdir()
    destination_dir.mkdir()
    source = source_dir / "input.txt"
    source.write_text("x", encoding="utf-8")
    with patch("core.agent.interaction.confirmation.gate", new=AsyncMock(return_value=None)):
        captured = await _run(
            f"cp {source} {destination_dir / 'output.txt'}",
            grants=[Grant(str(source_dir), "read")],
            approval_mode=FAIL_CLOSED_MODE,
        )
    assert str(destination_dir) in captured.writable
    assert not {str(source), str(source_dir)} & set(captured.writable)


async def test_system_overlapping_grant_is_not_a_standing_os_write_bind(host):
    captured = await _run("ls", grants=[Grant("/", "readwrite")], approval_mode=FAIL_CLOSED_MODE)
    assert "/" not in captured.writable


# The preset the user picked either waives confinement, or the command runs under the
# OS sandbox. "The host has no backend, so run it anyway" is not an outcome.


def _authorization(mode: str, workspace, *, writable=None, **access):
    decision = LocalAccessDecision(
        approval_mode=mode,
        unconfined=mode == APPROVAL_FULL,
        writable_roots=(str(workspace),) if writable is None else writable,
        **access,
    )
    return LocalCommandAuthorization("touch x", mode, decision, str(workspace))


@pytest.mark.parametrize("mode,confined", [(APPROVAL_FULL, False), ("something-new", True)])
async def test_only_the_unrestricted_preset_waives_confinement(mode, confined):
    with local_gate_context():
        outcome = await _authorize("ls", approval_mode=mode)
    assert outcome.ticket.local_command.confined is confined


@pytest.mark.parametrize("error", [SandboxUnavailableError, SandboxUnenforceableError])
def test_a_host_that_cannot_enforce_the_policy_refuses_the_command(error, tmp_path):
    with patch(_CONFINE, side_effect=error("本机缺少沙箱运行器")):
        with pytest.raises(LocalConfinementUnavailableError) as refused:
            _authorization(APPROVAL_ASK, tmp_path).confine()
    # The refusal also tells the user which choice would let this run.
    assert "本机缺少沙箱运行器" in str(refused.value) and "权限档" in str(refused.value)


@pytest.mark.parametrize("may_write", [True, False])
def test_a_command_can_write_its_own_session_directory_when_the_preset_lets_it(may_write, tmp_path):
    """The session directory lies inside the writable workspace, and narrower wins.

    Naming it as readable on its own took writing away from every command.
    """
    session = tmp_path / "workspace" / ".sessions" / "one"
    session.mkdir(parents=True)
    writable = (str(tmp_path / "workspace"),) if may_write else ()
    with patch(_CONFINE) as confine:
        _authorization(
            APPROVAL_ASK, session, writable=writable, denied_paths=(str(tmp_path),)
        ).confine()
    [policy, context] = confine.call_args.args
    entries = policy.filesystem.resolve(context).entries
    around = [entry for entry in entries if session.is_relative_to(entry.path)]
    assert around[-1].access is (AccessMode.WRITE if may_write else AccessMode.READ)
