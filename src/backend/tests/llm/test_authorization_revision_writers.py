"""Every writer of authorization and capability state moves its revision, and only at commit.

Pins: the revision row is the transaction's last write (no lock held across the
rest of a revoking transaction), listeners register with the model package
whatever else a process imports, raw and side-store writers move the revision,
an account answer resting on a missing row is never kept, and a file tool's
project check and team path never read the database on the event loop.
"""

import subprocess
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import event, update

from core.db.models import ChatSession, ContentBlock, TeamMember
from tests.storage.project_fixtures import team  # noqa: F401 - fixture

_BACKEND = Path(__file__).resolve().parents[2]


def _access(db):
    from core.db.access_revision import read_revision

    db.expire_all()
    return read_revision(db)


def _capability(db):
    from core.db.capability_revision import read_revision

    db.expire_all()
    return read_revision(db)


class _Statements:
    def __init__(self, engine):
        self.engine, self.loop_thread, self.all, self.on_loop = engine, threading.current_thread(), [], []

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._capture)
        event.listen(self.engine, "commit", self._commit)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._capture)
        event.remove(self.engine, "commit", self._commit)

    def _capture(self, conn, cursor, statement, *args):
        self.all.append(statement)
        if threading.current_thread() is self.loop_thread:
            self.on_loop.append(statement)

    def _commit(self, conn):
        self.all.append("COMMIT")


def test_the_revision_is_written_at_commit_after_every_other_write(team):
    db, _ = team
    before = _access(db)
    with _Statements(db.get_bind()) as statements:
        db.query(TeamMember).filter_by(team_id="t", user_id="bob").one().file_permission = "editor"
        db.flush()
        assert not any("content_blocks" in sql for sql in statements.all)  # no lock taken yet
        db.add(ContentBlock(id="later-write", payload={}))
        db.commit()
    revision_writes = [i for i, sql in enumerate(statements.all) if "INTO content_blocks" in sql]
    assert len(revision_writes) == 2  # the unrelated row, then the revision
    assert statements.all[revision_writes[-1] + 1] == "COMMIT"
    assert _access(db) != before


def test_a_rolled_back_transaction_moves_nothing(team):
    db, _ = team
    before = _access(db)
    db.query(TeamMember).filter_by(team_id="t", user_id="bob").one().file_permission = "editor"
    db.flush()
    db.rollback()
    db.add(ContentBlock(id="unrelated", payload={}))
    db.commit()
    assert _access(db) == before


def test_one_transaction_moving_both_revisions_writes_each_once(team):
    from core.db.models import AdminSkill

    db, _ = team
    access, capability = _access(db), _capability(db)
    with _Statements(db.get_bind()) as statements:
        db.execute(update(AdminSkill).values(is_enabled=False))
        db.execute(update(ChatSession).where(ChatSession.chat_id == "bob").values(project_id=None, user_id="bob"))
        db.commit()
    upserts = [sql for sql in statements.all if "INTO content_blocks" in sql]
    assert len(upserts) == 2
    assert _access(db) != access and _capability(db) != capability


def test_listeners_register_with_the_models_package():
    """A process that imports only the models still moves both revisions."""
    probe = (
        "import core.db.models\n"
        "from sqlalchemy import event\n"
        "from sqlalchemy.orm import Session\n"
        "import sys\n"
        "from core.db import access_revision, capability_revision\n"
        "assert 'core.projects.source' not in sys.modules\n"
        "assert 'core.sandbox.permissions.revision' not in sys.modules\n"
        "from core.db import revision_commit\n"
        "assert event.contains(Session, 'before_flush', revision_commit._mark_flush)\n"
        "assert event.contains(Session, 'do_orm_execute', revision_commit._mark_statement)\n"
        "assert {access_revision._REVISION_KEY, capability_revision.REVISION_KEY} <= revision_commit._keys\n"
    )
    result = subprocess.run([sys.executable, "-c", probe], cwd=_BACKEND, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_a_chat_committed_after_the_first_dispatch_is_seen_by_the_next(team):
    from core.sandbox.permissions.authority import ApprovalAuthority
    from core.sandbox.permissions.dispatch_models import PermissionEnforcementError, PermissionRuntime
    from core.sandbox.permissions.revision import RunAuthorization

    db, _ = team
    runtime = PermissionRuntime(chat_id="late", user_id="alice", interactive=True, approval_available=True,
                                authority=ApprovalAuthority.ACCOUNT)
    authorization = RunAuthorization()
    assert isinstance(authorization.prepare(runtime).runtime, PermissionEnforcementError)

    db.add(ChatSession(chat_id="late", user_id="alice"))  # an insert: the access revision stays
    db.commit()
    facts = authorization.prepare(runtime)
    assert not isinstance(facts.runtime, BaseException)
    assert facts.runtime.approval_mode


def test_a_settled_account_answer_is_kept_until_the_revision_moves(team, monkeypatch):
    from core.sandbox.permissions import account
    from core.sandbox.permissions.authority import ApprovalAuthority
    from core.sandbox.permissions.dispatch_models import PermissionRuntime
    from core.sandbox.permissions.revision import RunAuthorization

    reads = []
    original = account.account_policy
    monkeypatch.setattr(account, "account_policy", lambda *a: reads.append(a) or original(*a))
    runtime = PermissionRuntime(chat_id="alice", user_id="alice", interactive=True, approval_available=True,
                                authority=ApprovalAuthority.ACCOUNT)
    authorization = RunAuthorization()
    for _ in range(3):
        authorization.prepare(runtime)
    assert len(reads) == 1


def test_skill_icon_writes_move_the_capability_revision(team):
    from core.capabilities.skills import icons

    db, _ = team
    before = _capability(db)
    icons.set_skill_icon(db, "s", "preset:doc")
    after_set = _capability(db)
    assert after_set != before
    icons.delete_skill_icon(db, "s")
    assert _capability(db) != after_set


def test_profile_bulk_writes_move_the_capability_revision(team):
    from core.db.models.evolution import EvolutionAgentProfile

    db, _ = team
    db.add(EvolutionAgentProfile(profile_id="p", version="v1", task_types=[], scope={}, payload={},
                                 is_active=True))
    db.commit()
    before = _capability(db)
    db.query(EvolutionAgentProfile).update({"is_active": False})
    db.commit()
    assert _capability(db) != before


@pytest.mark.asyncio
async def test_team_file_tool_path_and_scope_are_resolved_off_the_event_loop(team):
    from core.llm.tools.scoped_path import scoped_path
    from core.projects.edition import ProjectScope
    from core.sandbox.workspace.resolution import to_physical_path

    db, project = team
    scope = ProjectScope(project_id=project.project_id, kind="team", root_folder_id=project.linked_team_folder_id,
                         folder_name="Shared", team_id="t")
    expected = to_physical_path("notes.md", "alice", session_id="alice", scope=scope)
    with _Statements(db.get_bind()) as statements:
        # No permission ticket: the scope verdict is read too, in the same thread.
        error, physical = await scoped_path(scope, "alice", "notes.md", session_id="alice", write=True)
    assert (error, physical) == (None, expected)
    assert statements.all and statements.on_loop == []

    error, physical = await scoped_path(scope, "stranger", "notes.md", session_id="stranger")
    assert error == {"error": "项目不存在或无权访问", "status": 403} and physical is None


@pytest.mark.asyncio
async def test_without_a_project_scope_the_path_is_resolved_in_place(monkeypatch):
    from core.llm.tools import scoped_path as module

    def worker_thread(*args):
        raise AssertionError("no thread hop without a project scope")

    monkeypatch.setattr(module, "_resolve", worker_thread)
    assert await module.scoped_path(None, "alice", "/workspace/a.txt", session_id="alice") == (
        None, module.to_physical_path("/workspace/a.txt", "alice", session_id="alice")
    )
    assert await module.scoped_path(None, "alice") == (None, None)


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
