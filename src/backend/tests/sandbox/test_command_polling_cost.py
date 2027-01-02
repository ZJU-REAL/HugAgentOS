"""What pages and loops poll leaves the commands' output in the database and rewrites nothing."""

import time

import pytest
from core.foundation.db.models import ChatRun, ChatSession, UserShadow
from core.foundation.db.models.command import CommandTask
from core.workspace.sandbox.commands import store, subscription
from core.workspace.sandbox.constants import COMMAND_LEASE_SECONDS
from sqlalchemy import event, text
from tests.db_support import file_engine, session_factory


@pytest.fixture
def commands(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "commands.sqlite")
    factory = session_factory(engine)
    monkeypatch.setattr(store, "SessionLocal", factory)
    statements = []
    with factory() as db:
        db.add(UserShadow(user_id="u", username="u"))
        db.flush()
        db.add(ChatSession(chat_id="c", user_id="u", title="t"))
        db.add(CommandTask(
            task_id="cmd_1", chat_id="c", user_id="u", sandbox_session_id="s", command="x" * 500, status="running",
            owner="w", lease_until=time.time() + COMMAND_LEASE_SECONDS, stdout="big output", background=True,
            result_metadata={"output_omitted_chars": 0}))
        db.commit()
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    yield factory, statements
    engine.dispose()


def test_lists_and_notices_do_not_read_the_output(commands):
    factory, statements = commands
    assert [(r["task_id"], len(r["command"]), r["background"]) for r in store.list_owned("u", "c")] == [("cmd_1", 200, True)]
    store.finish("cmd_1", "completed")
    statements.clear()
    assert [r["notice_status"] for r in store.pending_notices()] == ["pending"]
    assert not any("stdout" in statement for statement in statements)


def test_a_quiet_observation_writes_only_when_the_lease_needs_it(commands):
    factory, statements = commands
    assert store.collect("cmd_1", "w", {"status": "running"})
    assert not any(s.startswith("UPDATE") for s in statements)
    with factory() as db:
        db.query(CommandTask).update({"lease_until": time.time() + 1})
        db.commit()
    assert store.collect("cmd_1", "w", {"status": "running"})
    with factory() as db:
        assert db.get(CommandTask, "cmd_1").lease_until > time.time() + COMMAND_LEASE_SECONDS / 2
    with pytest.raises(RuntimeError):
        store.collect("cmd_1", "someone-else", {"status": "running"})


def test_elapsed_time_alone_is_not_written_but_still_reported(commands, monkeypatch):
    factory, statements = commands
    clock = [time.time()]
    monkeypatch.setattr(store.time, "time", lambda: clock[0])
    store.collect("cmd_1", "w", {"status": "running", "stdout": "x", "execution_time_ms": 1000})
    statements.clear()
    clock[0] += 5
    assert store.collect("cmd_1", "w", {"status": "running", "execution_time_ms": 6000})
    assert not any(s.startswith("UPDATE") for s in statements)
    seen = store.read("cmd_1", "u", "s")
    assert 5900 <= seen["execution_time_ms"] <= 6100 and "observed_at" not in seen
    store.collect("cmd_1", "w", {"status": "exited", "exit_code": 0, "execution_time_ms": 7000})
    clock[0] += 60
    assert store.read("cmd_1", "u", "s")["execution_time_ms"] == 7000


def test_subscription_lists_launched_runs_only(commands):
    factory, _ = commands
    with factory() as db:
        for run_id, snapshot in (("launched", {"kind": "chat"}), ("reserved", None), ("old", {"kind": "chat"})):
            db.add(ChatRun(run_id=run_id, chat_id="c", user_id="u", message_id=run_id, status="running", recovery_snapshot=snapshot))
            db.add(CommandTask(task_id=f"t-{run_id}", chat_id="c", user_id="u", sandbox_session_id="s", command="x",
                               status="completed", notice_status="delivered", delivery_mode="followup", notice_run_id=run_id))
        db.flush()
        db.execute(text("UPDATE chat_runs SET recovery_snapshot = 'null' WHERE run_id = 'old'"))
        db.commit()
    assert subscription.snapshot("c", "u") == ["launched"]


def test_a_late_failure_does_not_delete_the_promoted_restore_point(tmp_path, monkeypatch):
    from core.foundation.db.models import ChatSandboxSnapshot, SandboxSnapshotDeletion
    from core.foundation.infra.time import utc_now
    from core.workspace.sandbox.providers.opensandbox.instances import snapshot_store

    engine = file_engine(tmp_path / "snapshots.sqlite")
    factory = session_factory(engine)
    factory.configure(autoflush=False)  # like the application's sessions
    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", factory)
    with factory() as db:
        db.add(UserShadow(user_id="u", username="u"))
        db.flush()
        db.add(ChatSession(chat_id="c", user_id="u", title="t"))
        db.commit()
    now = utc_now()
    snapshot_store.record_creating("c", sandbox_id="s", snapshot_id="snapA", started_at=now, failures=0)
    snapshot_store.promote_job("c", "snapA", expires_at=now)
    failure = dict(sandbox_id="s", remote_left=True, started_at=now, error="timeout", retry_after=lambda n: now)
    snapshot_store.record_failure("c", attempt_snapshot_id="snapA", **failure)
    with factory() as db:
        assert db.get(ChatSandboxSnapshot, "c").snapshot_id == "snapA"
        assert db.query(SandboxSnapshotDeletion).count() == 0
    # A failure nobody recorded before still queues its remote snapshot for deletion.
    snapshot_store.record_failure("c", attempt_snapshot_id="snapB", **failure)
    with factory() as db:
        assert [row.snapshot_id for row in db.query(SandboxSnapshotDeletion)] == ["snapB"]
    engine.dispose()
