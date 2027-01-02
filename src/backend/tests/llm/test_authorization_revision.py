"""Authorization is resolved once per grant revision, and every revoking write moves it.

A revocation is seen by the next tool call; an unchanged revision costs one
revision read per dispatch, off the event loop.
"""

import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event, update
from sqlalchemy.orm.attributes import flag_modified

from core.foundation.db.revisions import access_revision
from core.foundation.db.revisions import capability_revision
from core.foundation.db.models import AdminMcpServer, AdminSkill, ChatSession, ContentBlock, TeamMember, UserShadow
from core.workspace.sandbox.permissions.authority import ApprovalAuthority
from core.workspace.sandbox.permissions.tickets import PermissionEnforcementError, PermissionRuntime
from tests.storage.project_fixtures import team  # noqa: F401 - fixture


def _access_revision(db):
    db.expire_all()
    return access_revision.read_revision(db)


def _capability_revision(db):
    db.expire_all()
    return capability_revision.read_revision(db)


def _changes(db, write, read=_access_revision):
    before = read(db)
    write()
    db.commit()
    return read(db) != before


def _member(db, user):
    return db.query(TeamMember).filter_by(team_id="t", user_id=user).one()


def test_grant_writes_move_the_access_revision_and_conversation_activity_does_not(team):
    from core.foundation.auth.accounts.users import UserService
    from core.foundation.infra.time import utc_now

    db, project = team
    chat = db.get(ChatSession, "alice")

    def set_chat(chat_id, **values):
        return db.execute(update(ChatSession).where(ChatSession.chat_id == chat_id).values(**values))

    assert not _changes(db, lambda: setattr(chat, "title", "renamed"))
    assert not _changes(db, lambda: set_chat("alice", next_message_seq=ChatSession.next_message_seq + 1))
    assert not _changes(db, lambda: db.add(ChatSession(chat_id="fresh", user_id="alice")))
    assert not _changes(db, lambda: setattr(project, "last_activity_at", utc_now()))

    def preset_in_place():
        user = db.get(UserShadow, "alice")
        user.extra_data = {**(user.extra_data or {})}
        user.extra_data["tool_approval_mode"] = "ask"
        flag_modified(user, "extra_data")

    assert _changes(db, lambda: setattr(_member(db, "bob"), "file_permission", "editor"))
    assert _changes(db, lambda: setattr(chat, "project_id", project.project_id))
    assert _changes(db, lambda: UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"}))
    assert _changes(db, preset_in_place)
    assert _changes(db, lambda: db.query(ChatSession).filter_by(chat_id="fresh").delete())
    assert _changes(db, lambda: set_chat("bob", deleted_at=utc_now()))
    assert _changes(db, lambda: db.delete(_member(db, "bob")))
    # Admin switch-offs too: the capability revision is only observed once a second per process.
    assert _changes(db, lambda: db.execute(
        update(AdminSkill).where(AdminSkill.skill_id == "s").values(is_enabled=False)))
    assert _changes(db, lambda: db.execute(
        update(AdminMcpServer).where(AdminMcpServer.server_id == "m").values(is_enabled=False)))


def test_side_store_and_bulk_writes_move_the_capability_revision(team):
    from core.capabilities.skills import icons
    from core.foundation.db.models.evolution import EvolutionAgentProfile

    db, _ = team
    db.add(EvolutionAgentProfile(profile_id="p", version="v1", task_types=[], scope={}, payload={},
                                 is_active=True))
    db.commit()
    for write in (
        lambda: icons.set_skill_icon(db, "s", "preset:doc"),
        lambda: icons.delete_skill_icon(db, "s"),
        lambda: db.query(EvolutionAgentProfile).update({"is_active": False}),
    ):
        assert _changes(db, write, _capability_revision)


def test_a_rolled_back_savepoint_does_not_swallow_a_later_bump(team):
    db, _ = team
    before = _access_revision(db)
    member = _member(db, "bob")
    savepoint = db.begin_nested()
    member.file_permission = "editor"
    db.flush()  # bumps inside the savepoint
    savepoint.rollback()
    db.delete(_member(db, "bob"))
    db.commit()
    assert _access_revision(db) != before


class _Statements:
    """Records SQL statements and commits, and the statements issued on the event-loop thread.

    The capability revision is re-observed at most once a second; while recording,
    that observation is held so a slow run cannot add its read to the count.
    """

    def __init__(self, engine):
        self.engine, self.loop_thread, self.all, self.on_loop = engine, threading.current_thread(), [], []

    def __enter__(self):
        capability_revision.current_revision()  # settle the observation before counting
        self._interval = capability_revision._CHECK_INTERVAL_S
        capability_revision._CHECK_INTERVAL_S = float("inf")
        event.listen(self.engine, "before_cursor_execute", self._capture)
        event.listen(self.engine, "commit", self._commit)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._capture)
        event.remove(self.engine, "commit", self._commit)
        capability_revision._CHECK_INTERVAL_S = self._interval

    def _capture(self, conn, cursor, statement, *args):
        self.all.append(statement)
        if threading.current_thread() is self.loop_thread:
            self.on_loop.append(statement)

    def _commit(self, conn):
        self.all.append("COMMIT")


def test_both_revisions_are_written_once_at_commit_after_every_other_write(team):
    """No revision-row lock is held across the rest of a revoking transaction."""
    db, _ = team
    access, capability = _access_revision(db), _capability_revision(db)
    with _Statements(db.get_bind()) as statements:
        _member(db, "bob").file_permission = "editor"
        db.execute(update(AdminSkill).values(is_enabled=False))
        db.flush()
        assert not any("INTO content_blocks" in sql for sql in statements.all)
        db.add(ContentBlock(id="later-write", payload={}))
        db.commit()
    assert ["INTO content_blocks" in sql for sql in statements.all[-4:-1]] == [True] * 3
    assert statements.all[-1] == "COMMIT"
    assert sum("INTO content_blocks" in sql for sql in statements.all) == 3
    assert _access_revision(db) != access and _capability_revision(db) != capability


def test_listeners_register_with_the_models_package():
    """A process that imports only the models still moves both revisions."""
    probe = (
        "import sys\n"
        "import core.foundation.db.models\n"
        "from sqlalchemy import event\n"
        "from sqlalchemy.orm import Session\n"
        "from core.foundation.db.revisions import access_revision, capability_revision, revision_commit\n"
        "assert 'core.workspace.sandbox.permissions.revision' not in sys.modules\n"
        "assert event.contains(Session, 'before_flush', revision_commit._mark_flush)\n"
        "assert event.contains(Session, 'do_orm_execute', revision_commit._mark_statement)\n"
        "assert {access_revision._REVISION_KEY, capability_revision.REVISION_KEY} <= revision_commit._keys\n"
    )
    backend = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "-c", probe], cwd=backend, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


_NO_ACCESS = {"error": "项目不存在或无权访问", "status": 403}


def _team_scope(project):
    from core.workspace.projects.edition import ProjectScope

    return ProjectScope(project_id=project.project_id, kind="team", root_folder_id=project.linked_team_folder_id,
                        folder_name="Shared", team_id="t")


def _account_runtime(user, chat_id=None, **kwargs):
    return PermissionRuntime(chat_id=chat_id or user, user_id=user, interactive=True, approval_available=True,
                             authority=ApprovalAuthority.ACCOUNT, **kwargs)


def _write_hook(scope, user):
    from core.agent.tools.permissions import ToolPermissionService
    from core.agent.tools.permissions.hook import ToolPermissionHook
    from core.workspace.sandbox.permissions.tool_specs import ToolPermissionRegistry, builtin_tool_permission

    registry = ToolPermissionRegistry()
    registry.register("Write", builtin_tool_permission("Write"), source="test")
    return ToolPermissionHook(ToolPermissionService(registry, _account_runtime(user, project_scope=scope)))


def _invocation(call_id, tool, **args):
    return SimpleNamespace(metadata={"tool_call_id": call_id}, operation_name=tool, data={"tool_args": args})


async def _write_call(hook, scope, user, call_id):
    from core.agent.tools.workspace_access import current_scope_error

    decision = await hook(_invocation(call_id, "Write", file_path="/workspace/out.txt", content="x"))
    assert decision.kind.name == "CONTINUE", decision
    with hook.bind(call_id):
        return current_scope_error(scope, user, write=True), current_scope_error(scope, user)


@pytest.mark.asyncio
async def test_write_dispatch_reuses_authorization_until_a_grant_write(team):
    from core.foundation.auth.accounts.users import UserService

    db, project = team
    UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"})
    scope = _team_scope(project)
    hook = _write_hook(scope, "alice")
    assert await _write_call(hook, scope, "alice", "warm") == (None, None)

    with _Statements(db.get_bind()) as statements:
        for index in range(5):
            assert await _write_call(hook, scope, "alice", f"call-{index}") == (None, None)
    # Authorization costs one revision read per dispatch: no account, project or
    # team membership query, no lock. Mapping the logical path onto the team
    # space still reads its folders, like the tool body does; everything runs
    # off the event loop.
    authorization = [sql for sql in statements.all if "FROM team_folders" not in sql and sql != "COMMIT"]
    assert len(authorization) == 5, authorization
    assert all("content_blocks" in sql for sql in authorization), authorization
    assert statements.on_loop == []
    assert not any("BEGIN IMMEDIATE" in sql or "FOR UPDATE" in sql for sql in statements.all)

    # Demotion to viewer takes effect on the very next dispatch.
    alice = _member(db, "alice")
    alice.role, alice.file_permission = "member", "viewer"
    db.commit()
    write_error, read_error = await _write_call(hook, scope, "alice", "after-demotion")
    assert write_error == {"error": "当前项目只读", "status": 403}
    assert read_error is None

    # Leaving the team removes access entirely.
    db.delete(alice)
    db.commit()
    assert await _write_call(hook, scope, "alice", "after-removal") == (_NO_ACCESS, _NO_ACCESS)


@pytest.mark.asyncio
async def test_account_preset_change_reaches_the_next_dispatch(team, monkeypatch):
    from unittest.mock import AsyncMock
    from core.foundation.auth.accounts.users import UserService
    from core.workspace.sandbox.permissions import account

    db, _ = team
    reads = []
    original = account.account_policy
    monkeypatch.setattr(account, "account_policy", lambda *a: reads.append(a) or original(*a))
    gate = AsyncMock(return_value={"error": "not approved"})
    monkeypatch.setattr("core.agent.interaction.confirmation.gate", gate)
    from core.agent.tools.permissions.hook import ToolPermissionHook
    from tests.llm.test_approval_modes import _service, _tool_call
    from tests.orchestration.hook_support import make_adapter

    service = _service("ask")
    service.runtime = replace(service.runtime, user_id="alice", chat_id="alice",
                              authority=ApprovalAuthority.ACCOUNT)
    hook = ToolPermissionHook(service)
    adapter = make_adapter(hook.spec(), permission_policy=hook)

    async def delete_file():
        async def execute(**kwargs):
            yield "executed"
        agent = SimpleNamespace(state=SimpleNamespace(context=[], run_id="permission-test"))
        call = {"tool_call": _tool_call("space_delete", {"path": "/myspace/a.txt"})}
        return [x async for x in adapter.on_acting(agent, call, execute)]

    UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"})
    assert await delete_file() == ["executed"]
    assert await delete_file() == ["executed"]
    assert len(reads) == 1  # stored preset read once while nothing changed
    UserService(db).update_user_metadata("alice", {"tool_approval_mode": "ask"})
    assert await delete_file() != ["executed"]
    assert gate.await_count == 1 and len(reads) == 2


@pytest.mark.asyncio
async def test_project_environment_hook_recomputes_only_when_the_revision_moves(monkeypatch):
    from fastapi import HTTPException
    from core.agent.assembly.request import AgentRequest
    from core.agent.assembly.selection import project_environment
    from core.workspace.sandbox.permissions import revision

    stamp = [("cap", "access-1", 0)]
    monkeypatch.setattr(revision, "authorization_stamp", lambda: stamp[0])
    policy = project_environment.ProjectEnvironmentPolicy(
        agent_ids=frozenset(), plugin_ids=frozenset(), skill_ids=frozenset(), mcp_ids=frozenset({"data"}),
    )
    current = [policy]
    resolves = []

    def resolve(request):
        resolves.append(request)
        return replace(current[0], verified_at=revision.authorization_stamp())

    monkeypatch.setattr(project_environment, "_resolve", resolve)
    request = AgentRequest(run_id="run", project_environment=resolve(None))
    resolves.clear()
    project_environment.validate_project_environment(request)
    assert resolves == []

    stamp[0] = ("cap", "access-2", 0)  # an unrelated grant write: same policy
    project_environment.validate_project_environment(request)
    project_environment.validate_project_environment(request)
    assert len(resolves) == 1 and request.project_environment.verified_at == stamp[0]

    stamp[0] = ("cap", "access-3", 0)  # the bound connector was revoked
    current[0] = replace(policy, mcp_ids=frozenset())
    with pytest.raises(HTTPException) as error:
        project_environment.validate_project_environment(request)
    assert error.value.status_code == 403


def test_unreadable_or_unsettled_revision_is_never_trusted():
    computed = []
    memo = capability_revision.RevisionMemo()
    for stamp, key in ((None, "key"), (None, "key"), (("a",), "key"), (("a",), "key"), (("a",), "other")):
        memo.get(stamp, key, lambda: computed.append((stamp, key)))
    assert computed == [(None, "key"), (None, "key"), (("a",), "key"), (("a",), "other")]


@pytest.mark.asyncio
async def test_ungoverned_tools_only_check_the_account(team):
    """A tool the registry does not govern reads no scope and resolves no paths,
    but a chat that lost its owner still blocks it."""
    from core.foundation.infra.time import utc_now

    db, project = team
    scope = _team_scope(project)
    hook = _write_hook(scope, "alice")
    invocation = _invocation("w", "web_search", query="x")
    assert (await hook(invocation)).kind.name == "CONTINUE"
    with _Statements(db.get_bind()) as statements:
        assert (await hook(invocation)).kind.name == "CONTINUE"
    assert len(statements.all) == 1 and "content_blocks" in statements.all[0], statements.all

    db.get(ChatSession, "alice").deleted_at = utc_now()
    db.commit()
    assert (await hook(invocation)).kind.name == "REJECT"


def test_a_chat_committed_after_the_first_dispatch_is_seen_by_the_next(team):
    from core.workspace.sandbox.permissions.revision import RunAuthorization

    db, _ = team
    runtime = _account_runtime("alice", "late")
    authorization = RunAuthorization()
    assert isinstance(authorization.prepare(runtime).runtime, PermissionEnforcementError)

    db.add(ChatSession(chat_id="late", user_id="alice"))  # an insert: the access revision stays
    db.commit()
    facts = authorization.prepare(runtime)
    assert not isinstance(facts.runtime, BaseException)
    assert facts.runtime.approval_mode


@pytest.mark.asyncio
async def test_team_file_tool_path_and_scope_are_resolved_off_the_event_loop(team):
    from core.agent.tools.results import ToolFailure
    from core.agent.tools.workspace_access import WorkspaceAccess
    from core.workspace.sandbox.path_rules.resolution import to_physical_path

    db, project = team
    scope = _team_scope(project)
    expected = to_physical_path("notes.md", "alice", session_id="alice", scope=scope)
    with _Statements(db.get_bind()) as statements:
        # No permission ticket: the scope verdict is read too, in the same thread.
        physical = await WorkspaceAccess(user_id="alice", chat_id="alice", scope=scope).resolve("notes.md", write=True)
    assert physical == expected
    assert statements.all and statements.on_loop == []

    with pytest.raises(ToolFailure) as refused:
        await WorkspaceAccess(user_id="stranger", chat_id="stranger", scope=scope).resolve("notes.md")
    assert refused.value.payload == _NO_ACCESS


def test_gate_security_reads_the_grants_store_once(tmp_path, monkeypatch):
    from features.desktop.local import grants

    monkeypatch.setattr(grants, "_data_dir", lambda: tmp_path)
    grants.add_grant(str(tmp_path / "work"), "read")
    grants.set_policy({"out_of_scope": "block"})
    loads = []
    original = grants._load
    monkeypatch.setattr(grants, "_load", lambda: loads.append(1) or original())

    gate_grants, policy = grants.security_for_gate("ask")
    assert len(loads) == 1
    assert [(g.path, g.mode) for g in gate_grants] == [(g.path, g.mode) for g in grants.grants_for_gate()]
    assert policy == grants.policy_for_gate("ask") and policy.out_of_scope == "block"
