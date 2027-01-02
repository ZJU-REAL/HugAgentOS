"""Concurrency and migration regressions for durable automation admission."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from core.foundation.db.engine import Base
from features.automation.admission import admit
from features.automation.models import ScheduledTaskRun
from features.automation.service import AutomationService
from tests.features.automation.run_fixtures import load_migration

_OLD_RUNS_TABLE = """CREATE TABLE scheduled_task_runs (
    run_id TEXT PRIMARY KEY, status TEXT NOT NULL,
    CONSTRAINT scheduled_task_runs_status_check
      CHECK (status IN ('running', 'success', 'failed')))"""


def test_two_connections_cannot_consume_same_trigger(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'admit.sqlite'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        svc = AutomationService(db)
        task = svc.create_task(user_id="u", task_type="prompt", prompt="run",
                               cron_expression="0 18 * * *")
        svc.request_manual_trigger(task)
        task_id = task.task_id
    rendezvous = threading.Barrier(2)
    def after_read(conn, cursor, statement, parameters, context, many):
        if statement.startswith("SELECT scheduled_tasks.") and "EXISTS" in statement:
            rendezvous.wait(timeout=5)
    event.listen(engine, "after_cursor_execute", after_read)
    def accept():
        with factory() as db:
            try:
                return admit(db, 1)
            except OperationalError as exc:
                assert "locked" in str(exc).lower()
                return []
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(accept), pool.submit(accept)]
            results = [future.result(timeout=10) for future in futures]
    finally:
        event.remove(engine, "after_cursor_execute", after_read)
    assert sum(map(len, results)) == 1
    with factory() as db:
        assert db.query(ScheduledTaskRun).count() == 1
        assert AutomationService(db).get_task(task_id, "u").run_count == 1
        assert admit(db, 1) == []
    engine.dispose()




@pytest.mark.parametrize("path", [
    "src/backend/alembic/versions/automationqueue01_pending.py",
    "ce/overlay/src/backend/alembic/versions/ce_0032_automation_queue.py",
])
def test_downgrade_refuses_to_erase_pending_work(path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    module = load_migration(path)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text(_OLD_RUNS_TABLE))
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
            connection.execute(text("INSERT INTO scheduled_task_runs VALUES ('q', 'pending')"))
            with pytest.raises(RuntimeError, match="Drain pending"):
                module.downgrade()
            connection.execute(text("DELETE FROM scheduled_task_runs"))
            module.downgrade()
    engine.dispose()
