"""Regression coverage for the tool-permission hardening pass."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from core.llm.factory.runtime.evidence import _default_allow_builtin_tools
from core.sandbox.constants import DOMAIN_LOCAL_COMMAND, DOMAIN_LOCAL_PATH, DOMAIN_MYSPACE
from core.sandbox.permissions.dispatch_models import PermissionEnforcementError, PermissionRuntime
from core.sandbox.permissions.models import Policy
from core.sandbox.permissions.tool_specs import builtin_tool_permission
from tests.llm.conftest import local_gate_context, make_permission_service, make_tool_call


def _runtime(**overrides) -> PermissionRuntime:
    return PermissionRuntime(**{"chat_id": "chat-1", "user_id": "user-1", "interactive": True, "approval_available": True, **overrides})


@pytest.mark.parametrize(
    "tool_name,file_path,in_myspace",
    [
        ("Write", "/workspace/myspace/user-1/report.docx", True),
        ("Edit", "/workspace/myspace/user-1/report.docx", True),
        ("Write", "/myspace/a.txt", True),
        ("Write", "/workspace/scratch/tmp.txt", False),
        ("Write", "/workspace/myspace/user-2/x.txt", False),
    ],
    ids=["write-physical", "edit-physical", "write-logical", "workspace-scratch", "other-users-myspace"],
)
def test_myspace_path_domain_classification(tool_name, file_path, in_myspace):
    domains = [intent.domain for intent in builtin_tool_permission(tool_name).resolver({"file_path": file_path, "content": "x"}, _runtime())]
    assert (DOMAIN_MYSPACE in domains) is in_myspace


@pytest.mark.parametrize("tool_name", ["Glob", "Grep"])
def test_optional_path_argument_falls_back_to_the_tool_default(tool_name):
    intents = builtin_tool_permission(tool_name).resolver({"pattern": "*.py"}, _runtime())
    assert [intent.domain for intent in intents] == [DOMAIN_LOCAL_PATH]


@pytest.mark.asyncio
async def test_trusted_unattended_run_bypasses_builtin_tool_confirmation():
    service = make_permission_service("Write", interactive=False, default_allow=True, source="native")
    outcome = await service.authorize(make_tool_call("Write", {"file_path": "/myspace/a.txt", "content": "x"}, call_id="tc-1"))
    assert outcome.proceed is True and outcome.ticket is not None
    assert outcome.ticket.authorizes_path("/workspace/myspace/user-1/a.txt", "write")
    assert outcome.audit["decision"] == "allow_trusted_unattended"


@pytest.mark.asyncio
async def test_trusted_unattended_run_issues_a_confined_builtin_bash_ticket():
    service = make_permission_service("Bash", interactive=False, default_allow=True, source="native")
    with patch("core.config.local_mode.local_mode_enabled", return_value=True):
        outcome = await service.authorize(make_tool_call("Bash", {"command": "touch /tmp/x"}, call_id="tc-1"))
    assert outcome.proceed is True and outcome.ticket is not None
    assert [intent.domain for intent in outcome.ticket.intents] == [DOMAIN_LOCAL_COMMAND]
    assert outcome.ticket.local_command is not None and outcome.ticket.local_command.command == "touch /tmp/x"
    assert outcome.ticket.local_command.approval_mode == "ask" and outcome.ticket.local_command.confined is True
    assert outcome.audit["decision"] == "allow_trusted_unattended"


@pytest.mark.asyncio
async def test_trusted_unattended_run_still_obeys_a_policy_denial():
    service = make_permission_service("Read", interactive=False, default_allow=True, source="native")
    with local_gate_context(policy=Policy(out_of_scope="block")):
        outcome = await service.authorize(make_tool_call("Read", {"file_path": "/etc/shadow"}, call_id="tc-1"))
    assert outcome.proceed is False and outcome.ticket is None and outcome.audit["decision"] == "deny"


@pytest.mark.parametrize(
    "channel_origin,automation_run,expected",
    [(None, False, False), ({}, False, False), ({"channel_id": "feishu-bot"}, False, True), (None, True, True)],
)
def test_only_external_channels_and_automation_default_allow_builtins(channel_origin, automation_run, expected):
    assert _default_allow_builtin_tools(channel_origin=channel_origin, automation_run=automation_run) is expected


def test_permission_enforcement_error_is_not_an_oserror():
    assert not issubclass(PermissionEnforcementError, OSError)
