"""Database models load no matter which module a fresh process imports first."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]

MODELS_COMPLETE = """
import core.foundation.db as db
import core.foundation.db.models as models
from core.foundation.db import ChatSession, Team, get_db
from core.foundation.db.models import *  # noqa: F403
from core.foundation.db.models import ProjectMember, Team as ModelTeam
assert ModelTeam is Team and ProjectMember is models.ProjectMember
assert {"Team", "ChatSessionUserState"} <= set(models.__all__)
assert {"Team", "ProjectMember", "ChatSession"} <= set(db.Base.registry._class_registry)
"""
AUTOMATION_RELATIONSHIPS_RESOLVE = """
from features.automation.models import ScheduledTask
from sqlalchemy.orm import configure_mappers
configure_mappers()
assert ScheduledTask.user.property.mapper.class_.__name__ == "UserShadow"
"""


@pytest.mark.parametrize(
    "entry, check",
    [
        ("edition_ee.db.model_extensions", MODELS_COMPLETE),
        ("edition_ee.db.models.feedback", MODELS_COMPLETE),
        ("core.foundation.db.utc_datetime", MODELS_COMPLETE),
        ("core.foundation.auth.accounts.local_users", MODELS_COMPLETE),
        ("core.foundation.db.personal.file_names", MODELS_COMPLETE),
        ("core.foundation.db.personal.file_indexes", MODELS_COMPLETE),
        ("core.foundation.db.revisions.revision_commit", MODELS_COMPLETE),
        ("features.automation.models", AUTOMATION_RELATIONSHIPS_RESOLVE),
        ("extensions.mcp_servers.automation_task_mcp.server", AUTOMATION_RELATIONSHIPS_RESOLVE),
        (
            "core.foundation.db.engine, core.foundation.db.utc_datetime",
            "assert 'core.foundation.db.models' not in sys.modules",
        ),
    ],
)
def test_cold_process_can_import_from_any_entry_point(entry, check, tmp_path):
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR"}
    }
    env.update(
        PYTHONPATH=str(BACKEND),
        HOME=str(tmp_path),
        PYTHONUTF8="1",
        REDIS_URL="",
        DATABASE_URL=f"sqlite:///{tmp_path / 'main.db'}",
        SQLITE_FALLBACK_URL=f"sqlite:///{tmp_path / 'fallback.db'}",
    )
    result = subprocess.run(
        [sys.executable, "-c", f"import sys, {entry}\n{check}"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        timeout=90,
    )
    assert result.returncode == 0, result.stdout
