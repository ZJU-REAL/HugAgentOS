"""Construct interrupted execution state for ownership/fault-injection tests."""
import importlib.util
from pathlib import Path
from uuid import uuid4
from core.foundation.infra.time import utc_now
from features.automation.models import ScheduledTaskRun


def load_migration(relative):
    path = Path(__file__).resolve().parents[5] / relative
    spec = importlib.util.spec_from_file_location("automation_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def running_run(db, task_id, lease_token=None):
    run = ScheduledTaskRun(
        run_id="run_" + uuid4().hex[:16], task_id=task_id,
        status="running", lease_token=lease_token, started_at=utc_now(),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run
