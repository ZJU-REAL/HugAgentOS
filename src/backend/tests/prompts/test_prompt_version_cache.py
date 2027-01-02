"""Active prompt versions are read once per capability revision, and every write moves it."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import sessionmaker

from core.foundation.db.revisions import capability_revision
from core.foundation.db.revisions import config_revision
from core.foundation.db.models import ContentBlock
from core.foundation.db.upgrades.prompt_pool_upgrade import create_prompt_pool_tables
from core.agent.prompt_pool import rendering as prompt_rendering
from core.agent.prompt_pool import storage as prompt_storage
from core.agent.prompt_pool import versions as prompt_versions
from tests.db_support import file_engine, share_factory


@pytest.fixture
def pool(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "pool.db", tables=[ContentBlock.__table__])
    create_prompt_pool_tables(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(prompt_storage, "SessionLocal", factory)
    share_factory(monkeypatch, factory)
    monkeypatch.setattr(prompt_versions.process_state(), "active", capability_revision.RevisionMemo())
    capability_revision._expire_observed()
    reads = []
    real = prompt_storage.get_active_version

    def counting(kind, db=None):
        reads.append(kind)
        return real(kind, db=db)

    monkeypatch.setattr(prompt_storage, "get_active_version", counting)
    yield factory, reads
    capability_revision._expire_observed()
    engine.dispose()


def _save(kind: str, content: str) -> None:
    prompt_versions.upsert_version(kind, "default", parts=[{"part_id": "p", "content": content}])
    prompt_versions.activate_version(kind, "default")


def test_turns_reuse_the_active_version_until_a_write(pool):
    _, reads = pool
    _save("code_exec", "FIRST")
    reads.clear()

    for _ in range(5):  # five turns
        assert prompt_rendering.render_kind_segment("code_exec") == "FIRST"
    assert reads == ["code_exec"]

    _save("code_exec", "SECOND")  # this worker sees its own write at once
    assert prompt_rendering.render_kind_segment("code_exec") == "SECOND"
    assert reads == ["code_exec", "code_exec"]


def test_another_workers_write_is_seen_once_the_revision_moves(pool):
    factory, reads = pool
    _save("plan_tool", "BEFORE")
    assert prompt_versions.get_active_version("plan_tool")["parts"][0]["content"] == "BEFORE"

    # Another worker: writes the row and bumps the revision in its transaction.
    with factory() as db:
        db.execute(
            prompt_storage._V.update()
            .where(prompt_storage._V.c.kind == "plan_tool")
            .values(parts=[{"part_id": "p", "content": "AFTER"}])
        )
        config_revision.bump_revision(db, capability_revision.REVISION_KEY, "other-worker")
        db.commit()
    capability_revision._expire_observed()  # the next once-a-second revision read

    assert prompt_versions.get_active_version("plan_tool")["parts"][0]["content"] == "AFTER"


def test_callers_own_the_returned_version(pool):
    _save("system", "ROLE")
    first = prompt_versions.get_active_version("system")
    first["parts"].clear()
    assert prompt_versions.get_active_version("system")["parts"][0]["content"] == "ROLE"


def test_unreadable_revision_reads_through(pool, monkeypatch):
    _, reads = pool
    _save("system", "ROLE")
    reads.clear()
    monkeypatch.setattr(capability_revision, "current_revision", lambda: None)
    prompt_versions.get_active_version("system")
    prompt_versions.get_active_version("system")
    assert reads == ["system", "system"]
