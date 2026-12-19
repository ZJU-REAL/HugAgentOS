"""Local bash permission integration."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from core.llm.tools.sandbox_tool import register_bash
from core.sandbox.constants import APPROVAL_ASK, FAIL_CLOSED_MODE
from core.sandbox.oslayer import AccessMode, NetworkPolicy, SandboxUnavailableError
from core.sandbox.permissions.dispatch_models import CURRENT_PERMISSION_TICKET
from core.sandbox.permissions.models import Grant, Policy
from tests.llm.command_test_support import command_tool_state  # noqa: F401
from tests.llm.conftest import (
    FakeToolkit,
    local_gate_context,
    make_permission_service,
    make_tool_call,
    tool_payload,
)

pytestmark = pytest.mark.usefixtures("command_tool_state")
_CONFINE = "core.sandbox.permissions.os_gate.confine"


def _host_provider(execute=None):
    async def _unreachable(_req):
        raise AssertionError("execution should not have been reached")

    async def start(req, yield_time_ms=10000):
        result = await (execute or _unreachable)(req)
        return {
            "stdout": result.stdout, "stderr": result.stderr, "exit_code": result.exit_code,
            "execution_time_ms": result.execution_time_ms, "status": "exited", "session_id": None,
        }

    return SimpleNamespace(runs_on_host=True, start_process=start)


def _patch_host_provider(execute=None):
    return patch("core.sandbox.get_sandbox_provider", return_value=_host_provider(execute))


def _capture_policy(captured: dict):
    def _capture(policy, context):
        captured["policy"] = policy
        captured["resolved"] = policy.filesystem.resolve(context)
        captured["writable"] = [root.root for root in captured["resolved"].roots_for(AccessMode.WRITE)]
        raise SandboxUnavailableError("stop after capture")

    return _capture


def _bash():
    toolkit = FakeToolkit()
    register_bash(toolkit, loader=None, chat_id="chat-1", user_id="user-1")
    return toolkit.fn


async def _authorize(command: str, *, interactive: bool, approval_mode: str = APPROVAL_ASK, **runtime_kw):
    service = make_permission_service("Bash", interactive=interactive, approval_mode=approval_mode, **runtime_kw)
    return await service.authorize(make_tool_call("Bash", {"command": command}, call_id="bash-1"))


async def _run_authorized(command: str, *, interactive: bool, approval_mode: str = APPROVAL_ASK, **runtime_kw):
    outcome = await _authorize(command, interactive=interactive, approval_mode=approval_mode, **runtime_kw)
    assert outcome.proceed is True and outcome.ticket is not None
    token = CURRENT_PERMISSION_TICKET.set(outcome.ticket)
    try:
        return await _bash()(command)
    finally:
        CURRENT_PERMISSION_TICKET.reset(token)


async def test_noninteractive_confirm_is_rejected_before_execution():
    with local_gate_context(sandbox_env=True):
        outcome = await _authorize("curl https://example.com", interactive=False)
    assert outcome.proceed is False and outcome.payload["status"] == "blocked_non_interactive"


async def test_local_bash_execution_boundary_rejects_missing_ticket():
    with patch.dict("os.environ", {"SANDBOX_TOOLS_ENABLED": "true"}), patch("core.config.local_mode.local_mode_enabled", return_value=True):
        payload = tool_payload(await _bash()("ls"))
    assert payload["blocked"] is True and "授权票据" in payload["error"]


@pytest.mark.parametrize("approval_mode", [APPROVAL_ASK, FAIL_CLOSED_MODE])
async def test_a_command_that_cannot_be_confined_is_refused(approval_mode):
    with local_gate_context(sandbox_env=True), patch(_CONFINE, side_effect=SandboxUnavailableError("sandbox unavailable")), _patch_host_provider():
        payload = tool_payload(await _run_authorized("ls -la", interactive=True, approval_mode=approval_mode))
    assert payload["blocked"] is True and payload["sandbox_unavailable"] is True


async def test_the_execution_boundary_forwards_the_launch_and_the_command_verbatim():
    executed = {}

    async def _execute(req):
        executed.update(script=req.script_content, launch=req.sandbox_launch)
        return SimpleNamespace(stdout="ok", stderr="", exit_code=0, execution_time_ms=1)

    with local_gate_context(sandbox_env=True), _patch_host_provider(_execute):
        payload = tool_payload(await _run_authorized("ls -la", interactive=True))

    assert payload.get("blocked") is None and payload["exit_code"] == 0
    assert executed["script"] == "ls -la" and executed["launch"] is not None and executed["launch"].argv_prefix


@pytest.mark.parametrize(
    "policy,expected_network",
    [(Policy(danger={"network": "block"}), NetworkPolicy.RESTRICTED), (Policy(), NetworkPolicy.ENABLED)],
    ids=["network-blocked", "network-open"],
)
async def test_network_policy_controls_sandbox_network(policy, expected_network):
    captured: dict = {}
    with local_gate_context(policy=policy, sandbox_env=True), patch(_CONFINE, new=_capture_policy(captured)), _patch_host_provider():
        await _run_authorized("ls -la", interactive=True)
    assert captured["policy"].network is expected_network


async def test_approved_copy_only_adds_destination_to_one_shot_write_set():
    captured: dict = {}
    with TemporaryDirectory() as tmp:
        source_dir, destination_dir = Path(tmp) / "source", Path(tmp) / "destination"
        source_dir.mkdir()
        destination_dir.mkdir()
        source, destination = source_dir / "input.txt", destination_dir / "output.txt"
        source.write_text("x", encoding="utf-8")

        with (
            local_gate_context(grants=[Grant(str(source_dir), "read")], sandbox_env=True),
            patch("core.llm.tools.confirmation.gate", new=AsyncMock(return_value=None)),
            patch(_CONFINE, new=_capture_policy(captured)),
            _patch_host_provider(),
        ):
            payload = tool_payload(await _run_authorized(f"cp {source} {destination}", interactive=True, approval_mode=FAIL_CLOSED_MODE))

    assert payload["sandbox_unavailable"] is True
    assert str(destination_dir) in captured["writable"]
    assert str(source) not in captured["writable"] and str(source_dir) not in captured["writable"]


async def test_system_overlapping_grant_is_not_a_standing_os_write_bind():
    captured: dict = {}
    with local_gate_context(grants=[Grant("/", "readwrite")], sandbox_env=True), patch(_CONFINE, new=_capture_policy(captured)), _patch_host_provider():
        payload = tool_payload(await _run_authorized("ls", interactive=True, approval_mode=FAIL_CLOSED_MODE))
    assert payload["sandbox_unavailable"] is True and "/" not in captured["writable"]


async def test_an_unattended_run_is_confined_like_an_interactive_one():
    captured: dict = {}
    with local_gate_context(sandbox_env=True), patch(_CONFINE, new=_capture_policy(captured)), _patch_host_provider():
        outcome = await _authorize("ls -la", interactive=False, default_allow=True, approval_mode=APPROVAL_ASK)
        assert outcome.ticket is not None and outcome.ticket.local_command is not None and outcome.ticket.local_command.confined is True
        token = CURRENT_PERMISSION_TICKET.set(outcome.ticket)
        try:
            response = await _bash()("ls -la")
        finally:
            CURRENT_PERMISSION_TICKET.reset(token)
    assert tool_payload(response)["sandbox_unavailable"] is True and captured["policy"] is not None
