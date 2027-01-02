"""API execution must not inherit the account's private runtime context."""

import hashlib
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from core.agent.api_access import tools as agent_tools
from core.agent.api_access.scope import (
    apply_api_scope,
    artifact_in_scope,
    parse_api_scope,
    scope_mcp_servers,
)
from core.agent.api_access.skills import ApiSkillStager, read_skill_files
from fastapi import HTTPException
from tests.db_support import file_engine, session_factory, share_factory
from tests.llm.conftest import FakeToolkit, tool_payload


def scope(**updates):
    value = {
        "version": 1,
        "owner_user_id": "owner",
        "api_key_id": "ak_123",
        "agent_id": "agent_123",
        "chat_id": "api_chat",
        "sandbox_user_id": "api_ak_123",
        "sandbox_session_id": "api_" + hashlib.sha256(b"ak_123:api_chat").hexdigest()[:40],
    }
    return {**value, **updates}


def parsed(**updates):
    return parse_api_scope(
        scope(**updates), owner_user_id="owner", chat_id="api_chat", agent_id="agent_123"
    )


def test_api_execution_removes_private_context():
    context = {
        "user_id": "owner",
        "chat_id": "api_chat",
        "agent_id": "agent_123",
        "direct_agent_id": "agent_123",
        "agent_api_scope": scope(),
        "memory_enabled": True,
        "memory_write_enabled": True,
        "memory_scope_user_id": "owner",
        "project_id": "private-project",
        "channel_origin": {"channel_id": "private-channel"},
        "visible_subagents": [{"agent_id": "other"}],
    }
    scoped = {
        "memory_enabled": False,
        "memory_write_enabled": False,
        "memory_scope_user_id": "api_ak_123",
        "project_id": None,
        "channel_origin": None,
        "visible_subagents": [],
    }
    result = apply_api_scope(context)
    assert {key: result[key] for key in scoped} == scoped
    assert context["memory_enabled"] is True


@pytest.mark.parametrize(
    "updates",
    [
        {"owner_user_id": "intruder"},
        {"chat_id": "other"},
        {"agent_id": "other"},
        {"sandbox_user_id": "owner"},
        {"version": 2},
        {"sandbox_session_id": "../private"},
    ],
)
def test_tampered_api_scope_fails_closed(updates):
    with pytest.raises(ValueError):
        parsed(**updates)


def test_mcp_scope_replaces_identity_and_preserves_exact_kb_grants():
    headers = {
        "x-current-user-id": "owner",
        "X-Chat-Id": "private",
        "X-Channel-Id": "secret",
        "X-Allowed-Kb-Ids": "kb_selected",
        "X-Allowed-Dataset-Ids": "",
    }
    config = {"kb": {"url": "http://kb", "headers": headers}}
    result = scope_mcp_servers(config, parsed())["kb"]["headers"]
    assert result["X-Current-User-Id"] == "api_ak_123"
    assert result["X-Chat-Id"] == "api_chat" and "X-Channel-Id" not in result
    assert result["X-Allowed-Kb-Ids"] == "kb_selected"
    assert result["X-Allowed-Dataset-Ids"] == "__agent_api_no_kb__"
    assert headers["x-current-user-id"] == "owner"
    with pytest.raises(ValueError, match="stdio"):
        scope_mcp_servers({"host": {"command": "python"}}, parsed())


@pytest.fixture
def tools(monkeypatch):
    """The tools an API run gets, and the sandbox provider behind them."""
    requests = []

    async def start_process(req, yield_time_ms):
        requests.append(req)
        return {"stdout": req.user_id, "exit_code": 0}

    provider = SimpleNamespace(
        name="opensandbox", runs_on_host=False, requests=requests, start_process=start_process
    )
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: provider)
    toolkit = FakeToolkit()
    agent_tools.register_agent_api_tools(toolkit, parsed())
    return toolkit.tools, provider


async def test_api_bash_never_uses_account_identity_or_shared_process_runner(tools):
    registered, provider = tools
    provider.name = "script_runner"
    refused = tool_payload(await registered["Bash"]("pwd"))
    assert "隔离" in refused["error"] and provider.requests == []
    provider.name = "opensandbox"
    assert tool_payload(await registered["Bash"]("pwd"))["stdout"] == "api_ak_123"
    assert provider.requests[0].session_id == scope()["sandbox_session_id"]
    assert not {"read_chat", "list_related_chats"} & registered.keys()


@pytest.fixture
def artifact_db(tmp_path, monkeypatch):
    from core.foundation.db.models import Artifact, ChatSession, UserFolder, UserShadow

    models = (Artifact, ChatSession, UserShadow, UserFolder)
    engine = file_engine(tmp_path / "runtime.db", tables=[model.__table__ for model in models])
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)
    with factory() as db:
        db.add(UserShadow(user_id="owner", username="Owner"))
        db.add(
            ChatSession(
                chat_id="api_chat",
                user_id="owner",
                title="API",
                extra_data={"agent_id": "agent_123", "agent_api_scope": scope()},
            )
        )
        db.add(
            Artifact(
                artifact_id="output",
                user_id="owner",
                chat_id="api_chat",
                type="other",
                title="Output",
                filename="output.txt",
                size_bytes=10,
                mime_type="text/plain",
                storage_key="output.txt",
            )
        )
        db.commit()
    yield factory
    engine.dispose()


def test_artifacts_require_the_same_session_provenance_and_respect_deletion(artifact_db):
    from core.foundation.db.models import Artifact, ChatSession

    assert artifact_in_scope("output", parsed())
    with artifact_db() as db:
        db.get(Artifact, "output").deleted_at = datetime.now(timezone.utc)
        db.commit()
        assert not artifact_in_scope("output", parsed())
        db.get(Artifact, "output").deleted_at = None
        db.get(ChatSession, "api_chat").extra_data = {"agent_id": "agent_123"}
        db.commit()
    assert not artifact_in_scope("output", parsed())


async def test_pending_output_requires_trusted_metadata(artifact_db, monkeypatch, tools):
    metadata = {
        "source": "sandbox_get_artifact",
        "user_id": "owner",
        "chat_id": "api_chat",
        "agent_api_key_id": "ak_123",
    }
    monkeypatch.setattr(
        "core.workspace.files.artifacts.store.read_local_record", lambda _: {"metadata": metadata}
    )
    assert artifact_in_scope("pending", parsed())
    assert not artifact_in_scope("../private", parsed())
    metadata["agent_api_key_id"] = "another_key"
    assert not artifact_in_scope("pending", parsed())
    refused = tool_payload(await tools[0]["pin_to_workspace"](["pending"]))
    assert "当前 API 会话" in refused["error"]


async def test_selected_skills_are_staged_once_without_other_owner_packages(tmp_path):
    selected = tmp_path / "selected"
    selected.mkdir()
    (selected / "SKILL.md").write_text("selected skill")
    (tmp_path / "private.txt").write_text("private")
    provider = SimpleNamespace(put_file=AsyncMock())
    stager = ApiSkillStager({"selected": str(selected)})
    for _ in range(2):
        await stager.stage(provider, parsed())
    path = "/workspace/skills/selected/SKILL.md"
    provider.put_file.assert_awaited_once_with(
        scope()["sandbox_session_id"], path, b"selected skill", user_id="api_ak_123"
    )

    (selected / "leak").symlink_to(tmp_path / "private.txt")
    for name, reason in (("selected", "软链接"), ("../private", "标识")):
        with pytest.raises(ValueError, match=reason):
            read_skill_files({name: str(selected)})


async def test_api_sandbox_never_uses_general_pool_or_host_mounts(monkeypatch):
    import core.workspace.sandbox.providers.opensandbox.instances.creation as sessions

    user_pool = SimpleNamespace(acquire=AsyncMock(return_value=SimpleNamespace(id="api")))
    general_pool = SimpleNamespace(acquire=AsyncMock())
    host = SimpleNamespace(_jupyter_user_pool=user_pool, _pool=general_pool)
    result = await sessions.CreationMixin._create_session(host, "api_ak_123")
    assert result.user_id == "api_ak_123"
    user_pool.acquire.assert_awaited_once_with("api_ak_123")
    general_pool.acquire.assert_not_awaited()

    def reject_mount(*args):
        raise AssertionError("API container tried to mount host data")

    monkeypatch.setattr(sessions, "credential_mounts", reject_mount)
    create = AsyncMock(return_value=SimpleNamespace(id="new-container"))
    sdk = SimpleNamespace(Sandbox=SimpleNamespace(create=create))
    monkeypatch.setitem(sys.modules, "opensandbox", sdk)
    host = sessions.CreationMixin()
    host._make_config = lambda: None
    host._create_owned_sandbox = create
    host._session_expiry_s = lambda: 60
    host._image = "image"
    host._repoint_execd_direct = AsyncMock()
    # Even if the workspace hook offers a mount, API principals must receive none.
    host._additional_workspace_mounts = AsyncMock(return_value=([object()], {}))
    await host._create_jupyter_sandbox(user_id="api_ak_123")
    assert create.call_args.kwargs["volumes"] is None


async def test_generated_output_is_pinned_and_downloadable_only_with_its_key(
    artifact_db, monkeypatch, tools
):
    from core.agent.loop import pinned_files as workspace
    from core.foundation.auth.scoped_access.scoped_routes import enforce_scoped_route
    from core.foundation.db.models import Artifact
    from starlette.requests import Request

    registered, provider = tools
    records = {}

    async def get_file_to_path(session, src, dest, *, max_bytes, user_id):
        assert session == scope()["sandbox_session_id"] and user_id == "api_ak_123"
        dest.write_bytes(b"api output")
        return 10

    def save(path, *, name, mime_type, user_id, source, extra_metadata):
        assert path.read_bytes() == b"api output"
        item = {
            "file_id": "new_output",
            "name": name,
            "mime_type": mime_type,
            "size": 10,
            "storage_key": "test/output",
        }
        metadata = {"source": source, "user_id": user_id, **extra_metadata}
        records["new_output"] = {**item, "metadata": metadata}
        return item

    provider.get_file_to_path = get_file_to_path
    artifacts = "core.workspace.files.artifacts."
    monkeypatch.setattr(artifacts + "generated.store_generated_file_path", save)
    monkeypatch.setattr(artifacts + "store.read_local_record", records.get)
    monkeypatch.setattr(artifacts + "lookup.get_artifact", records.get)
    monkeypatch.setattr(artifacts + "service.require_artifact_storage_key", lambda fid, key: key)
    saved = await registered["sandbox_get_artifact"]("/workspace/new-output.txt")
    assert tool_payload(saved)["file_id"] == "new_output"
    with workspace.scope():
        assert tool_payload(await registered["pin_to_workspace"](["new_output"]))["ok"]
        assert workspace.get_pinned_file_ids() == ["new_output"]
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/files/new_output",
            "headers": [],
            "query_string": b"",
            "server": ("test", 80),
            "scheme": "http",
        }
    )
    user = SimpleNamespace(user_id="owner", api_key_id="ak_123", api_key_agent_id="agent_123")
    with artifact_db() as db:
        assert db.get(Artifact, "new_output").extra_data["agent_api_key_id"] == "ak_123"
        enforce_scoped_route(request, db, user)
        user.api_key_id = "other_key"
        with pytest.raises(HTTPException):
            enforce_scoped_route(request, db, user)
