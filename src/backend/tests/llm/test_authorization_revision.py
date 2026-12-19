"""Authorization is resolved once per grant revision, and every revoking write moves it.

Pins the behavior (a revocation is seen by the next tool call) and the cost
property (an unchanged revision costs one revision read per dispatch: no
project-environment graph, no account settings, no project queries, and nothing
on the event loop for the file tools).
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import event, update
from sqlalchemy.orm.attributes import flag_modified

from core.db.models import ChatSession, TeamMember, UserShadow
from tests.storage.project_fixtures import team  # noqa: F401 - fixture


def _access_revision(db):
    from core.db.access_revision import read_revision

    db.expire_all()
    return read_revision(db)


def _changes(db, write):
    before = _access_revision(db)
    write()
    db.commit()
    return _access_revision(db) != before


def test_grant_writes_move_the_access_revision_and_conversation_activity_does_not(team):
    from core.auth.users import UserService
    from core.infra.time import utc_now

    db, project = team
    chat = db.get(ChatSession, "alice")

    def rename():
        chat.title = "renamed"

    def allocate():
        db.execute(update(ChatSession).where(ChatSession.chat_id == "alice")
                   .values(next_message_seq=ChatSession.next_message_seq + 1))

    def touch_project():
        project.last_activity_at = utc_now()

    assert not _changes(db, rename)
    assert not _changes(db, allocate)
    assert not _changes(db, lambda: db.add(ChatSession(chat_id="fresh", user_id="alice")))
    assert not _changes(db, touch_project)

    def demote():
        db.query(TeamMember).filter_by(team_id="t", user_id="bob").one().file_permission = "editor"

    def bind_chat():
        chat.project_id = project.project_id

    def preset_in_place():
        user = db.get(UserShadow, "alice")
        user.extra_data = {**(user.extra_data or {})}
        user.extra_data["tool_approval_mode"] = "ask"
        flag_modified(user, "extra_data")

    assert _changes(db, demote)
    assert _changes(db, bind_chat)
    assert _changes(db, lambda: UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"}))
    assert _changes(db, preset_in_place)
    assert _changes(db, lambda: db.query(ChatSession).filter_by(chat_id="fresh").delete())
    assert _changes(db, lambda: db.execute(update(ChatSession).where(ChatSession.chat_id == "bob")
                                           .values(deleted_at=utc_now())))
    assert _changes(db, lambda: db.delete(db.query(TeamMember).filter_by(user_id="bob").one()))


def test_admin_capability_revocations_move_the_access_revision(team):
    """Read exactly per call, so every worker sees an admin switch-off at once
    (the capability revision is only observed once a second per process)."""
    from core.db.models import AdminMcpServer, AdminSkill

    db, _ = team
    assert _changes(db, lambda: db.execute(
        update(AdminSkill).where(AdminSkill.skill_id == "s").values(is_enabled=False)))
    assert _changes(db, lambda: db.execute(
        update(AdminMcpServer).where(AdminMcpServer.server_id == "m").values(is_enabled=False)))


def test_a_rolled_back_savepoint_does_not_swallow_a_later_bump(team):
    db, _ = team
    before = _access_revision(db)
    member = db.query(TeamMember).filter_by(team_id="t", user_id="bob").one()
    savepoint = db.begin_nested()
    member.file_permission = "editor"
    db.flush()  # bumps inside the savepoint
    savepoint.rollback()
    db.delete(db.query(TeamMember).filter_by(team_id="t", user_id="bob").one())
    db.commit()
    assert _access_revision(db) != before


class _Statements:
    """Counts SQL statements, and the ones issued on the calling (event-loop) thread.

    The capability revision is re-observed at most once a second; while counting,
    that observation is held so a slow run cannot add its read to the count.
    """

    def __init__(self, engine):
        import threading

        self.engine, self.loop_thread, self.all, self.on_loop = engine, threading.current_thread(), [], []

    def __enter__(self):
        from core.db import capability_revision

        capability_revision.current_revision()  # settle the observation before counting
        self._interval = capability_revision._CHECK_INTERVAL_S
        capability_revision._CHECK_INTERVAL_S = float("inf")
        event.listen(self.engine, "before_cursor_execute", self._capture)
        return self

    def __exit__(self, *exc):
        from core.db import capability_revision

        event.remove(self.engine, "before_cursor_execute", self._capture)
        capability_revision._CHECK_INTERVAL_S = self._interval

    def _capture(self, conn, cursor, statement, *args):
        import threading

        self.all.append(statement)
        if threading.current_thread() is self.loop_thread:
            self.on_loop.append(statement)


def _team_scope(project):
    from core.projects.edition import ProjectScope

    return ProjectScope(project_id=project.project_id, kind="team", root_folder_id=project.linked_team_folder_id,
                        folder_name="Shared", team_id="t")


def _write_hook(scope, user):
    from core.llm.tool_permissions import ToolPermissionService
    from core.llm.tool_permissions.hook import ToolPermissionHook
    from core.sandbox.permissions.authority import ApprovalAuthority
    from core.sandbox.permissions.dispatch_models import PermissionRuntime
    from core.sandbox.permissions.tool_specs import ToolPermissionRegistry, builtin_tool_permission

    registry = ToolPermissionRegistry()
    registry.register("Write", builtin_tool_permission("Write"), source="test")
    runtime = PermissionRuntime(chat_id=user, user_id=user, interactive=True, approval_available=True,
                                authority=ApprovalAuthority.ACCOUNT, project_scope=scope)
    return ToolPermissionHook(ToolPermissionService(registry, runtime))


async def _write_call(hook, scope, user, call_id):
    from core.llm.tools.project_source_access import current_scope_error

    invocation = SimpleNamespace(metadata={"tool_call_id": call_id}, operation_name="Write",
                                 data={"tool_args": {"file_path": "/workspace/out.txt", "content": "x"}})
    decision = await hook(invocation)
    assert decision.kind.name == "CONTINUE", decision
    with hook.bind(call_id):
        return current_scope_error(scope, user, write=True), current_scope_error(scope, user)


@pytest.mark.asyncio
async def test_write_dispatch_reuses_authorization_until_a_grant_write(team):
    from core.auth.users import UserService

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
    authorization = [sql for sql in statements.all if "FROM team_folders" not in sql]
    assert len(authorization) == 5, authorization
    assert all("content_blocks" in sql for sql in authorization), authorization
    assert statements.on_loop == []
    assert not any("BEGIN IMMEDIATE" in sql or "FOR UPDATE" in sql for sql in statements.all)

    # Demotion to viewer takes effect on the very next dispatch.
    db.query(TeamMember).filter_by(team_id="t", user_id="alice").one().role = "member"
    db.query(TeamMember).filter_by(team_id="t", user_id="alice").one().file_permission = "viewer"
    db.commit()
    write_error, read_error = await _write_call(hook, scope, "alice", "after-demotion")
    assert write_error == {"error": "当前项目只读", "status": 403}
    assert read_error is None

    # Leaving the team removes access entirely.
    db.delete(db.query(TeamMember).filter_by(team_id="t", user_id="alice").one())
    db.commit()
    assert await _write_call(hook, scope, "alice", "after-removal") == (
        {"error": "项目不存在或无权访问", "status": 403},
        {"error": "项目不存在或无权访问", "status": 403},
    )


@pytest.mark.asyncio
async def test_account_preset_change_reaches_the_next_dispatch(team, monkeypatch):
    from unittest.mock import AsyncMock
    from core.auth.users import UserService
    from core.sandbox.permissions import account

    db, _ = team
    reads = []
    original = account.account_policy
    monkeypatch.setattr(account, "account_policy", lambda *a: reads.append(a) or original(*a))
    gate = AsyncMock(return_value={"error": "not approved"})
    monkeypatch.setattr("core.llm.tools.confirmation.gate", gate)
    from dataclasses import replace
    from types import SimpleNamespace as Agent
    from core.llm.tool_permissions.hook import ToolPermissionHook
    from core.sandbox.permissions.authority import ApprovalAuthority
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
        agent = Agent(state=Agent(context=[], run_id="permission-test"))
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
    from dataclasses import replace
    from fastapi import HTTPException
    from core.llm.factory.request import AgentRequest
    from core.llm.runtime import project_environment
    from core.sandbox.permissions import revision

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
    for _ in range(10):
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


def test_unreadable_or_unsettled_revision_is_never_trusted(monkeypatch):
    from core.db.capability_revision import RevisionMemo

    computed = []
    memo = RevisionMemo()
    for stamp in (None, None):
        memo.get(stamp, "key", lambda: computed.append(1))
    assert len(computed) == 2
    memo.get(("a",), "key", lambda: computed.append(1))
    memo.get(("a",), "key", lambda: computed.append(1))
    memo.get(("a",), "other", lambda: computed.append(1))
    assert len(computed) == 4


@pytest.mark.asyncio
async def test_ungoverned_tools_only_check_the_account(team):
    """A tool the registry does not govern reads no scope and resolves no paths,
    but a chat that lost its owner still blocks it."""
    from core.infra.time import utc_now

    db, project = team
    scope = _team_scope(project)
    hook = _write_hook(scope, "alice")
    invocation = SimpleNamespace(metadata={"tool_call_id": "w"}, operation_name="web_search",
                                 data={"tool_args": {"query": "x"}})
    assert (await hook(invocation)).kind.name == "CONTINUE"
    with _Statements(db.get_bind()) as statements:
        assert (await hook(invocation)).kind.name == "CONTINUE"
    assert len(statements.all) == 1 and "content_blocks" in statements.all[0], statements.all

    db.get(ChatSession, "alice").deleted_at = utc_now()
    db.commit()
    assert (await hook(invocation)).kind.name == "REJECT"
