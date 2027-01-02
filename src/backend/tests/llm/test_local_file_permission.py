"""Local file tools share the same fail-closed host-path permission gate."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools.files.edit_tool import register_edit
from core.agent.tools.files.write_tool import register_write
from core.agent.tools.workspace_access import WorkspaceAccess
from core.workspace.sandbox import SandboxError
from core.workspace.sandbox.path_rules.resolution import to_physical_path, validate_workspace_path
from core.workspace.sandbox.permissions.models import Grant, Policy
from tests.llm.conftest import (
    FakeToolkit,
    authorized_call,
    local_gate_context,
    make_permission_service,
    make_tool_call,
    tool_payload,
)

_Toolkit = FakeToolkit
_service = make_permission_service
_call = make_tool_call
_payload = tool_payload


@pytest.fixture
def provider(monkeypatch):
    """The sandbox a file tool talks to; its files cannot be read."""
    remote = MagicMock()
    remote.name = "opensandbox"
    remote.get_file = AsyncMock(side_effect=SandboxError("missing"))
    remote.put_file = AsyncMock()
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: remote)
    return remote


async def test_read_grant_allows_read_but_not_unattended_write():
    grants = [Grant("/data/project", "read")]
    with local_gate_context(grants, Policy(out_of_scope="confirm")):
        service = _service("Read", "Write", interactive=False)
        path = "/data/project/a.txt"
        allowed = await service.authorize(_call("Read", {"file_path": path}))
        blocked = await service.authorize(_call("Write", {"file_path": path, "content": "x"}))
    assert allowed.proceed is True and allowed.ticket.authorizes_path(path, "read")
    assert blocked.proceed is False and blocked.payload["status"] == "blocked_non_interactive"


@pytest.mark.parametrize("tool_name", ["Glob", "Grep"])
async def test_a_search_without_a_path_is_ruled_on_where_it_searches(tool_name):
    with local_gate_context(policy=Policy(out_of_scope="block")):
        outcome = await _service(tool_name).authorize(_call(tool_name, {"pattern": "*.py"}))
        searched = to_physical_path(".", "user-1", session_id="chat-1")
    assert outcome.proceed is True, outcome.payload
    assert outcome.ticket.authorizes_path(searched, "read")


@pytest.mark.parametrize(
    "tool_name,interactive,chat_id",
    [("Read", True, None), ("read_image", False, "chat-1")],
    ids=["missing-chat-no-implicit-grant", "read-image-uses-local-read-gate"],
)
async def test_out_of_scope_confirm_blocks_when_approval_unavailable(
    tool_name, interactive, chat_id
):
    with local_gate_context(policy=Policy(out_of_scope="confirm")):
        outcome = await _service(tool_name, interactive=interactive, chat_id=chat_id).authorize(
            _call(tool_name, {"file_path": "/outside/secret.png"})
        )
    assert outcome.proceed is False and outcome.payload["status"] == "blocked_non_interactive"


def test_local_physical_path_is_the_canonical_identity_later_opened(tmp_path):
    outside, link = tmp_path / "outside", tmp_path / "link"
    outside.mkdir()
    link.symlink_to(outside, target_is_directory=True)
    with local_gate_context():
        opened = to_physical_path(str(link / "secret.txt"), user_id=None)
    assert opened == str(outside / "secret.txt")


async def test_local_write_overwrites_existing_host_file_without_prior_read(tmp_path, provider):
    target = tmp_path / "existing.txt"
    target.write_text("original", encoding="utf-8")
    provider.name = "script_runner"
    tools = ToolAssembly()
    register_write(tools, WorkspaceAccess(chat_id="chat-1", user_id="user-1"))
    with local_gate_context([Grant(str(tmp_path), "readwrite")]):
        service = _service("Write", interactive=False)
        written = await authorized_call(
            service, tools, "Write", file_path=str(target), content="replacement"
        )
    payload = _payload(written)
    assert payload["ok"] is True and payload["type"] == "update"
    assert "-original" in payload["diff"] and "+replacement" in payload["diff"]
    assert target.read_text(encoding="utf-8") == "replacement"
    provider.get_file.assert_not_called()


async def test_remote_tools_survive_a_sandbox_read_error(monkeypatch, provider):
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    monkeypatch.setattr(
        "core.agent.tools.workspace_access.sandbox_exec_bash", AsyncMock(return_value=(0, "", ""))
    )
    path, tools = "/workspace/scratch/new.txt", FakeToolkit()
    register_write(tools, WorkspaceAccess(chat_id="chat-remote", user_id="user-1"))
    created = _payload(await tools.fn(file_path=path, content="created remotely"))
    assert created["ok"] is True and created["type"] == "create"
    provider.put_file.assert_awaited_once()

    register_edit(tools, WorkspaceAccess(chat_id="chat-remote", user_id="user-1"))
    edited = _payload(await tools.fn(file_path=path, old_string="before", new_string="after"))
    assert edited["error"] == "读取文件失败: missing"


async def test_one_local_path_decision_reads_the_grants_store_once(tmp_path, monkeypatch):
    """A blocking policy stops the write before file I/O, from a single read of the store."""
    from features.desktop.local import grants

    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    monkeypatch.setattr(grants, "_data_dir", lambda: tmp_path)
    grants.set_policy({"workspace_write": "block", "out_of_scope": "block"})
    loads, original = [], grants._load
    monkeypatch.setattr(grants, "_load", lambda: loads.append(1) or original())
    outcome = await _service("Write").authorize(
        _call("Write", {"file_path": "/workspace/a.txt", "content": "x"})
    )
    assert outcome.proceed is False and outcome.payload["blocked"] is True
    assert len(loads) == 1


@pytest.mark.parametrize(
    "path,local,remote",
    [
        ("/myspace/notes.txt", False, True),  # My Space does not exist on the user's machine
        ("/workspace/local/proj/a.py", True, True),
        ("/Users/alice/Desktop/a.txt", True, False),  # host paths are only valid on the host
    ],
)
def test_accepted_paths_depend_on_where_the_run_executes(monkeypatch, path, local, remote):
    for enabled, accepted in ((True, local), (False, remote)):
        monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: enabled)
        assert (validate_workspace_path(path) is None) is accepted
