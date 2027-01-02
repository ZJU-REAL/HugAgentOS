"""Isolated project-instruction fixtures."""

from __future__ import annotations
from core.workspace.files.storage.factory import process_state as state_core_files_storage_factory

import pytest
from core.foundation.db.models import UserShadow
from core.workspace.projects.edition import ProjectService
from sqlalchemy.orm import sessionmaker
from core.foundation.db.engine import Base  # noqa: F401 (re-exported to tests)
from sqlalchemy import create_engine  # noqa: F401 (re-exported to tests)
from tests.db_support import file_engine, share_factory


@pytest.fixture
def env(tmp_path, monkeypatch):
    # No application DB, object store, model, or sandbox process is used.
    engine = file_engine(tmp_path / 'acceptance.db')
    factory = sessionmaker(bind=engine, autoflush=False)
    share_factory(monkeypatch, factory)
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    monkeypatch.setattr(state_core_files_storage_factory(), 'storage_instance', None)
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    with factory() as db:
        db.add_all(
            [UserShadow(user_id=u, username=u, email=f"{u}@example.com") for u in ("alice", "bob")]
        )
        db.commit()
        yield db, tmp_path
    engine.dispose()


def local(env):
    db, root = env
    folder = root / "project"
    folder.mkdir()
    p = ProjectService(db).create_local("alice", "Local", str(folder))
    return p, folder / "AGENTS.md"


def update(db, p, text, revision=None):
    return ProjectService(db).update(
        p.project_id,
        "alice",
        {
            "instructions": text,
            "instructions_revision": revision,
        },
        level="admin",
    )
