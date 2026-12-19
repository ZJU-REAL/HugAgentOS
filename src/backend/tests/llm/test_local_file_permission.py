"""Local file tools share the same fail-closed host-path permission gate."""
from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from core.infra.ephemeral import LocalEphemeralState
from core.llm.tools import confirmation as confirm
from core.llm.tools.edit_tool import register_edit
from core.llm.tools.write_tool import register_write
from core.sandbox import SandboxError
from core.sandbox.constants import (
    DECISION_ALLOW_SESSION,
    DECISION_DENY,
    KIND_LOCAL_CMD,
    KIND_LOCAL_PATH_PREFIX,
    KIND_MYSPACE,
    OP_LOCAL_READ,
    OP_LOCAL_WRITE,
    OP_WRITE,
)
from core.sandbox.permissions.dispatch_models import CURRENT_PERMISSION_TICKET
from core.sandbox.permissions.models import Grant, Policy
from core.sandbox.workspace.paths import session_root
from core.sandbox.workspace.resolution import to_physical_path
from tests.llm.conftest import (
    FakeToolkit,
    local_gate_context,
    make_permission_service,
    make_tool_call,
    tool_payload,
)


@pytest.fixture(autouse=True)
def isolated_permission_store(monkeypatch):
    store = LocalEphemeralState()
    monkeypatch.setattr("core.infra.ephemeral.get_ephemeral_state", lambda: store)
    monkeypatch.setattr("core.llm.runtime.interaction_store.get_ephemeral_state", lambda: store)
    monkeypatch.setattr(confirm.state.process_state(), "CHATS", {})


async def _pending_pair(chat_id):
    for _ in range(100):
        pending = confirm.get_all_pending(chat_id)
        if len(pending) == 2:
            return pending
        await asyncio.sleep(0.01)
    raise AssertionError("Expected two independent confirmation requests")


async def test_strict_workspace_write_is_blocked_before_file_io():
    with local_gate_context(policy=Policy(workspace_write="block", out_of_scope="block")):
        outcome = await make_permission_service("Write", interactive=True).authorize(
            make_tool_call("Write", {"file_path": "/workspace/a.txt", "content": "x"})
        )
    assert outcome.proceed is False and outcome.payload["blocked"] is True


async def test_read_grant_allows_read_but_not_unattended_write():
    with local_gate_context(grants=[Grant("/data/project", "read")], policy=Policy(out_of_scope="confirm")):
        service = make_permission_service("Read", "Write", interactive=False)
        allowed = await service.authorize(make_tool_call("Read", {"file_path": "/data/project/a.txt"}))
        blocked = await service.authorize(make_tool_call("Write", {"file_path": "/data/project/a.txt", "content": "x"}))
    assert allowed.proceed is True and allowed.ticket is not None
    assert blocked.proceed is False and blocked.payload["status"] == "blocked_non_interactive"


@pytest.mark.parametrize(
    "tool_name,args,interactive,chat_id",
    [
        ("Read", {"file_path": "/outside/a.txt"}, True, None),
        ("read_image", {"file_path": "/outside/secret.png"}, False, "chat-1"),
    ],
    ids=["missing-chat-no-implicit-grant", "read-image-uses-local-read-gate"],
)
async def test_out_of_scope_confirm_blocks_when_approval_unavailable(tool_name, args, interactive, chat_id):
    with local_gate_context(policy=Policy(out_of_scope="confirm")):
        outcome = await make_permission_service(tool_name, interactive=interactive, chat_id=chat_id).authorize(
            make_tool_call(tool_name, args)
        )
    assert outcome.proceed is False and outcome.payload["status"] == "blocked_non_interactive"


@pytest.mark.parametrize(
    "chat_id,allow_spec,deny_spec",
    [
        (
            "permission-domain-isolation",
            (OP_LOCAL_READ, "/outside/a.txt", KIND_LOCAL_CMD),
            (OP_WRITE, "/myspace/a.txt", KIND_MYSPACE),
        ),
        (
            "permission-local-action-isolation",
            (OP_LOCAL_READ, "/outside/a.txt", f"{KIND_LOCAL_PATH_PREFIX}read"),
            (OP_LOCAL_WRITE, "/outside/b.txt", f"{KIND_LOCAL_PATH_PREFIX}write"),
        ),
    ],
    ids=["myspace-vs-local-host", "local-read-vs-local-write"],
)
async def test_allow_session_is_isolated_across_permission_kinds(chat_id, allow_spec, deny_spec):
    allow_op, allow_path, allow_kind = allow_spec
    deny_op, deny_path, deny_kind = deny_spec
    deny_task = asyncio.create_task(confirm.gate(chat_id=chat_id, op=deny_op, logical_path=deny_path, interactive=True, kind=deny_kind))
    allow_task = asyncio.create_task(confirm.gate(chat_id=chat_id, op=allow_op, logical_path=allow_path, interactive=True, kind=allow_kind))
    pending = await _pending_pair(chat_id)
    allow_id = next(item["confirm_id"] for item in pending if item["kind"] == allow_kind)
    assert confirm.set_decision(chat_id, allow_id, DECISION_ALLOW_SESSION)["cascaded"] == []
    assert await asyncio.wait_for(allow_task, timeout=2) is None
    assert not deny_task.done()

    deny_id = next(item["confirm_id"] for item in confirm.get_all_pending(chat_id) if item["kind"] == deny_kind)
    confirm.set_decision(chat_id, deny_id, DECISION_DENY)
    assert await asyncio.wait_for(deny_task, timeout=2) is not None


def test_local_physical_path_is_the_canonical_identity_later_opened():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        outside, link = root / "outside", root / "link"
        outside.mkdir()
        link.symlink_to(outside, target_is_directory=True)
        with patch("core.config.local_mode.local_mode_enabled", return_value=True):
            assert to_physical_path(str(link / "secret.txt"), user_id=None) == str(outside / "secret.txt")


async def test_local_write_overwrites_existing_host_file_without_prior_read():
    with TemporaryDirectory() as tmp:
        target = Path(tmp) / "existing.txt"
        target.write_text("original", encoding="utf-8")
        toolkit = FakeToolkit()
        register_write(toolkit, chat_id="chat-1", user_id="user-1")
        provider = MagicMock(name="unused-provider")
        provider.name = "script_runner"
        with local_gate_context(grants=[Grant(tmp, "readwrite")]), patch("core.sandbox.get_sandbox_provider", return_value=provider):
            outcome = await make_permission_service("Write", interactive=False).authorize(
                make_tool_call("Write", {"file_path": str(target), "content": "replacement"})
            )
            assert outcome.proceed is True and outcome.ticket is not None
            token = CURRENT_PERMISSION_TICKET.set(outcome.ticket)
            try:
                payload = tool_payload(await toolkit.fn(file_path=str(target), content="replacement"))
            finally:
                CURRENT_PERMISSION_TICKET.reset(token)
        assert payload["ok"] is True and payload["type"] == "update"
        assert "-original" in payload["diff"] and "+replacement" in payload["diff"]
        assert target.read_text(encoding="utf-8") == "replacement"
        provider.get_file.assert_not_called()


async def test_remote_write_treats_missing_sandbox_file_as_a_create():
    toolkit = FakeToolkit()
    register_write(toolkit, chat_id="chat-remote-write", user_id="user-1")
    provider = MagicMock(name="remote-provider")
    provider.name = "opensandbox"
    provider.get_file = AsyncMock(side_effect=SandboxError("missing"))
    provider.put_file = AsyncMock()
    with (
        patch("core.config.local_mode.local_mode_enabled", return_value=False),
        patch("core.sandbox.get_sandbox_provider", return_value=provider),
        patch("core.llm.tools.write_tool.sandbox_exec_bash", new=AsyncMock(return_value=(0, "", ""))),
    ):
        payload = tool_payload(await toolkit.fn(file_path="/workspace/scratch/new.txt", content="created remotely"))
    assert payload["ok"] is True and payload["type"] == "create"
    provider.put_file.assert_awaited_once()


async def test_remote_edit_handles_a_sandbox_read_error_without_a_scope_error():
    toolkit = FakeToolkit()
    register_edit(toolkit, chat_id="chat-remote-edit", user_id="user-1")
    provider = MagicMock(name="remote-provider")
    provider.get_file = AsyncMock(side_effect=SandboxError("read failed"))
    with patch("core.config.local_mode.local_mode_enabled", return_value=False), patch("core.sandbox.get_sandbox_provider", return_value=provider):
        payload = tool_payload(await toolkit.fn(file_path="/workspace/scratch/existing.txt", old_string="before", new_string="after"))
    assert payload["error"] == "读取文件失败: read failed"


def test_gate_treats_the_session_directory_as_the_workspace(monkeypatch, tmp_path):
    monkeypatch.setattr("core.sandbox.workspace.paths.WORKSPACE", str(tmp_path))
    service = make_permission_service(chat_id="chat-1", user_id="u1", interactive=False)
    assert service._session_workspace() == session_root(str(tmp_path), "chat-1")

_Toolkit = FakeToolkit
_service = make_permission_service
_call = make_tool_call
_payload = tool_payload

async def test_one_local_path_decision_reads_the_grants_store_once(tmp_path, monkeypatch):
    """Grants and policy of one intent come from a single read of the grants store."""
    from features.desktop.local import grants

    monkeypatch.setattr(grants, "_data_dir", lambda: tmp_path)
    grants.set_policy({"workspace_write": "block", "out_of_scope": "block"})
    loads = []
    original = grants._load
    monkeypatch.setattr(grants, "_load", lambda: loads.append(1) or original())
    with patch("core.config.local_mode.local_mode_enabled", return_value=True):
        outcome = await _service("Write", interactive=True).authorize(
            _call("Write", {"file_path": "/workspace/a.txt", "content": "x"})
        )
    assert outcome.proceed is False and outcome.payload["blocked"] is True
    assert len(loads) == 1
