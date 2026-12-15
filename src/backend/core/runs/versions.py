"""Which prompt and skill versions a run used.

Prompt versions are stamped on ``chat_runs.prompt_versions`` when the run is admitted
(``core.db.models.chat_runs.record_prompt_versions``). Skill versions come from the
``skill_call_logs`` rows the run wrote while it read SKILL.md files; a run that loaded no
skill has none.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from core.infra.exceptions import ResourceNotFoundError
from core.infra.time import utc_now


def run_window(run) -> tuple:
    """The interval a run's log rows fall in. Runs of one chat never overlap."""
    start = run.started_at or run.created_at
    end = run.completed_at or utc_now()
    # Log rows are written by background tasks shortly after the call itself.
    return start, end + timedelta(seconds=30)


def get_run_versions(db: Session, run_id: str) -> dict[str, Any]:
    """``{'prompts': {kind: version_id}, 'skills': {skill_id: version}}``."""
    from core.db.models import ChatRun, SkillCallLog

    run = db.get(ChatRun, run_id)
    if run is None:
        raise ResourceNotFoundError("chat run", run_id)
    start, end = run_window(run)
    rows = (
        db.query(SkillCallLog.skill_id, SkillCallLog.skill_version)
        .filter(
            SkillCallLog.chat_id == run.chat_id,
            SkillCallLog.created_at >= start,
            SkillCallLog.created_at <= end,
        )
        .order_by(SkillCallLog.created_at)
        .all()
    )
    skills: dict[str, Any] = {}
    for skill_id, version in rows:
        # The first read decides: a run uses one version of a skill throughout.
        skills.setdefault(skill_id, version)
    return {"prompts": dict(run.prompt_versions or {}), "skills": skills}
