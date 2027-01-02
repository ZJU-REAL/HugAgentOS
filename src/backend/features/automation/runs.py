"""Conditional ownership writes for scheduled execution records."""
from core.foundation.infra.time import utc_now
from features.automation.models import ScheduledTaskRun


class AutomationRunRepository:
    def __init__(self, db):
        self.db = db

    def claim(self, run_id, lease_token, *, expected_token):
        if not lease_token:
            raise ValueError("Execution ownership token is required")
        count = self.db.query(ScheduledTaskRun).filter(
            ScheduledTaskRun.run_id == run_id, ScheduledTaskRun.status.in_(("pending", "running")),
            ScheduledTaskRun.lease_token == expected_token,
        ).update({ScheduledTaskRun.lease_token: lease_token, ScheduledTaskRun.status: "running"}, synchronize_session=False)
        self.db.commit()
        return count == 1

    def complete(self, run_id, *, lease_token, commit=True, **values):
        if not lease_token:
            raise ValueError("Execution ownership token is required")
        count = self.db.query(ScheduledTaskRun).filter(
            ScheduledTaskRun.run_id == run_id, ScheduledTaskRun.status == "running",
            ScheduledTaskRun.lease_token == lease_token,
        ).update({**values, "completed_at": utc_now()}, synchronize_session=False)
        self.db.commit() if commit else self.db.flush()
        if not count:
            return None
        self.db.expire_all()
        return self.db.get(ScheduledTaskRun, run_id)


def owned_run_guard(run_id, token):
    if not token:
        raise ValueError("Execution ownership token is required")

    def guard(db):
        return db.query(ScheduledTaskRun).filter(
            ScheduledTaskRun.run_id == run_id, ScheduledTaskRun.lease_token == token
        ).with_for_update().one_or_none() is not None

    return guard
