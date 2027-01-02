"""Project-instruction dispatch and tools."""

from __future__ import annotations

import json

import pytest
from core.agent.tools.workspace_access import WorkspaceAccess
from core.chat.schemas import ChatRequest
from core.workspace.projects.edition import ProjectService, build_project_ctx
from core.workspace.projects.instructions import ProjectInstructionsService
from tests.services.project_instructions_support import env, local, update


def test_chat_dispatch_expands_command_and_loads_fresh_rules(env):
    from core.chat.admission.agent_targets import resolve_chat_agent_targets
    from core.chat.admission.request_context import build_ctx as _build_ctx

    db, _ = env
    p = ProjectService(db).create_personal("alice", "Dispatch")
    req = ChatRequest(
        chat_id="new",
        message="/初始化指令",
        project_id=p.project_id,
        mode_slug="turbo",
        chat_mode="turbo",
    )
    routed, agent, execution, subcommand = resolve_chat_agent_targets(db, req, "alice")
    assert execution != req.message and "save_project_instructions" in execution
    assert routed.message == "/初始化指令"
    assert agent is None and subcommand is None
    assert routed.mode_slug == "standard" and routed.chat_mode != "turbo"
    ctx = _build_ctx(routed, "alice", [], [], [])
    assert ctx["project_init"] is True and ctx["project_id"] == p.project_id
    update(db, p, "Latest rules after initialization")
    normal = ChatRequest(chat_id="new", message="Continue work", project_id=p.project_id)
    ctx = _build_ctx(normal, "alice", [], [], [])
    assert ctx["project_instructions"] == "Latest rules after initialization"
    assert ctx["project_init"] is False


def test_combined_project_patch_preserves_metadata_with_production_session_settings(env):
    db, _ = env
    assert db.autoflush is False
    p, path = local(env)
    rev = ProjectInstructionsService(db).read(p)["instructions_revision"]
    result = ProjectService(db).update(
        p.project_id,
        "alice",
        {
            "instructions": "New instructions",
            "instructions_revision": rev,
            "name": "Renamed",
            "description": "New description",
            "memory_enabled": False,
        },
        level="admin",
    )
    assert result["name"] == "Renamed"
    assert result["description"] == "New description"
    assert result["memory_enabled"] is False
    assert path.read_text() == "New instructions"


@pytest.mark.asyncio
async def test_normal_chat_can_read_canonical_rules_but_has_no_init_write_tool(env):
    from core.agent.assembly.tools.definitions import ToolAssembly
    from core.agent.tools.reading.project_instructions_tool import (
        register_project_instruction_tools,
    )

    db, _ = env
    p = ProjectService(db).create_personal("alice", "Normal")
    update(db, p, "Current rules")
    collector = ToolAssembly()
    register_project_instruction_tools(
        collector,
        project_id=p.project_id,
        user_id="alice",
        allow_write=False,
    )
    assert not any(t.name == "save_project_instructions" for t in collector)
    read = next(t for t in collector if t.name == "read_project_instructions")._func
    assert json.loads((await read()).content[0].text)["instructions"] == "Current rules"
    # Permission is checked at execution time, not only at registration.
    p.owner_user_id = "bob"
    db.commit()
    assert json.loads((await read()).content[0].text)["status"] == 403


@pytest.mark.asyncio
async def test_read_tool_follows_the_live_root_rules_without_changing_nested_rules(
    env, monkeypatch
):
    from core.agent.assembly.tools.definitions import ToolAssembly
    from core.agent.tools.files.read_tool import register_read
    from core.workspace.files.spaces.access import personal_grant
    from core.workspace.files.storage import get_storage
    from core.workspace.projects.edition import project_scope_from_context
    from core.workspace.projects.files import ProjectFileService
    from core.workspace.sandbox import SandboxError

    db, _ = env
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    p = ProjectService(db).create_personal("alice", "ReadRoot")
    files = ProjectFileService(db)
    files.upload(p, "alice", b"NESTED-314", "child/AGENTS.md", "text/markdown")
    update(db, p, "STALE-314")
    scope = project_scope_from_context(build_project_ctx(db, p.project_id))
    grant = personal_grant("alice")

    class Provider:
        """The sandbox sees the account's space itself: a mount, not a copy."""

        async def get_file(self, session, path, **kwargs):
            assert path.startswith(grant.mount_path + "/")
            key = grant.key(path[len(grant.mount_path) + 1 :])
            if get_storage().stat_object(key) is None:
                raise SandboxError("file not found")
            return get_storage().download_bytes(key)

        async def put_file(self, *args, **kwargs):
            raise AssertionError("reading must not write to the mounted space")

    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: Provider())
    collector = ToolAssembly()
    register_read(
        collector,
        WorkspaceAccess(
            chat_id="read-init-test",
            user_id="alice",
            project_folder_name=scope.folder_name,
            scope=scope,
        ),
    )
    read = next(t for t in collector if t.name == "Read")._func
    root = f"/myspace/{scope.folder_name}/AGENTS.md"
    assert "STALE-314" in json.loads((await read(root)).content[0].text)["content"]
    update(db, p, "FRESH-628")
    result = json.loads((await read(root)).content[0].text)
    assert "FRESH-628" in result["content"] and "STALE" not in result["content"]
    nested = json.loads(
        (await read(f"/myspace/{scope.folder_name}/child/AGENTS.md")).content[0].text
    )
    assert "NESTED-314" in nested["content"]
    # A removed file must not come back from an earlier read.
    files.delete(p.project_id, "alice", "AGENTS.md")
    deleted = json.loads((await read(root)).content[0].text)
    assert "file not found" in deleted["error"] and "content" not in deleted
    p.owner_user_id = "bob"
    db.commit()
    assert json.loads((await read(root)).content[0].text)["status"] == 403
