"""Skill version history: every content change of an admin skill leaves a version."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from core.capabilities.skills import versions
from core.db.models import AdminSkill, AdminSkillVersion
from core.db.skill_versions_upgrade import seed_initial_skill_versions
from core.infra.exceptions import ResourceNotFoundError


def _content(body: str, version: str = "1.0.0") -> str:
    return f"---\nname: demo\ndescription: fixture\nversion: {version}\n---\n{body}\n"


def _skill(db, *, body="first", files=None, version="1.0.0") -> AdminSkill:
    row = AdminSkill(
        skill_id="demo",
        skill_content=_content(body, version),
        display_name="demo",
        description="fixture",
        version=version,
        extra_files=dict(files or {}),
    )
    db.add(row)
    db.commit()
    return row


def _labels(db):
    return [r.version for r in versions.list_versions(db, "demo")]


def test_a_new_skill_starts_its_history(db_session):
    _skill(db_session)
    rows = versions.list_versions(db_session, "demo")
    assert [(r.version, r.source, r.seq) for r in rows] == [("1.0.0", "import", 1)]


def test_editing_content_records_the_next_patch_version(db_session):
    row = _skill(db_session, files={"a.py": "print(1)"})
    with versions.version_context(db_session, source="manual", actor="admin-1"):
        row.skill_content = _content("second")
        db_session.commit()

    assert row.version == "1.0.1"
    # The frontmatter label follows the row, so a reader sees the same version.
    assert "version: 1.0.1" in row.skill_content
    newest = versions.get_version(db_session, "demo", "1.0.1")
    assert newest.source == "manual" and newest.created_by == "admin-1"
    assert newest.parent_version == "1.0.0"
    assert newest.extra_files == {"a.py": "print(1)"}
    assert "second" in newest.skill_content


def test_saving_identical_content_records_nothing(db_session):
    row = _skill(db_session)
    row.skill_content = _content("first")
    row.display_name = "renamed"
    db_session.commit()
    assert _labels(db_session) == ["1.0.0"]
    assert row.version == "1.0.0"


def test_unchanged_files_are_stored_once(db_session):
    row = _skill(db_session, files={"big.bin": "x" * 1000})
    row.skill_content = _content("second")
    db_session.commit()
    stored = {
        r.version: (r.extra_files, r.files_version)
        for r in db_session.query(AdminSkillVersion).all()
    }
    assert stored["1.0.1"] == (None, "1.0.0")
    assert versions.get_version(db_session, "demo", "1.0.1").extra_files == {"big.bin": "x" * 1000}


def test_a_writer_that_sets_a_new_label_keeps_it(db_session):
    row = _skill(db_session)
    row.skill_content = _content("second", "2.0.0")
    row.version = "2.0.0"
    db_session.commit()
    assert _labels(db_session) == ["2.0.0", "1.0.0"]


def test_minor_bump(db_session):
    row = _skill(db_session)
    with versions.version_context(db_session, source="correction", actor="a", bump="minor"):
        row.skill_content = _content("second")
        db_session.commit()
    assert row.version == "1.1.0"


def test_untracked_state_is_kept_as_a_baseline_before_it_is_replaced(db_session):
    _skill(db_session)
    # A writer that bypassed the ORM changed the skill without leaving history.
    db_session.execute(
        sa.update(AdminSkill.__table__)
        .where(AdminSkill.__table__.c.skill_id == "demo")
        .values(skill_content=_content("out of band"))
    )
    db_session.commit()
    db_session.expire_all()
    row = db_session.get(AdminSkill, "demo")
    row.skill_content = _content("third")
    db_session.commit()

    rows = {r.version: r for r in versions.list_versions(db_session, "demo")}
    assert rows["1.0.1"].source_ref == "baseline"
    assert "out of band" in rows["1.0.1"].skill_content
    assert "third" in rows["1.0.2"].skill_content


def test_create_version_and_rollback(db_session):
    _skill(db_session, files={"a.py": "v1"})
    created = versions.create_version(
        db_session,
        "demo",
        skill_content=_content("proposal"),
        extra_files={"a.py": "v2"},
        source="correction",
        source_ref="ticket-7",
        actor="reviewer",
    )
    db_session.commit()
    assert (created.version, created.source, created.source_ref) == ("1.0.1", "correction", "ticket-7")
    assert versions.current_snapshot(db_session, "demo")["extra_files"] == {"a.py": "v2"}

    restored = versions.rollback(db_session, "demo", "1.0.0", actor="reviewer", source_ref="ticket-7")
    db_session.commit()
    assert restored.version == "1.0.2"
    assert restored.source == "rollback"
    current = versions.current_snapshot(db_session, "demo")
    assert current["version"] == "1.0.2"
    assert "first" in current["skill_content"]
    assert current["extra_files"] == {"a.py": "v1"}
    # History is never rewritten.
    assert _labels(db_session) == ["1.0.2", "1.0.1", "1.0.0"]


def test_unknown_version_and_skill(db_session):
    _skill(db_session)
    with pytest.raises(ResourceNotFoundError):
        versions.get_version(db_session, "demo", "9.9.9")
    with pytest.raises(ResourceNotFoundError):
        versions.current_snapshot(db_session, "missing")


def test_deleting_a_skill_drops_its_history(db_session):
    row = _skill(db_session)
    db_session.delete(row)
    db_session.commit()
    assert db_session.query(AdminSkillVersion).count() == 0


def test_list_leaves_file_contents_out_by_default(db_session):
    _skill(db_session, files={"a.py": "x"})
    (row,) = versions.list_versions(db_session, "demo")
    assert row.extra_files == {} and row.file_names == ["a.py"]
    (full,) = versions.list_versions(db_session, "demo", include_files=True)
    assert full.extra_files == {"a.py": "x"}


def test_seed_gives_existing_skills_their_first_version_once(db_session):
    # Simulate a skill written before the history table existed.
    db_session.execute(
        AdminSkill.__table__.insert().values(
            skill_id="legacy",
            skill_content=_content("legacy", "3.1.0"),
            display_name="legacy",
            description="x",
            version="3.1.0",
            extra_files={"f": "1"},
            is_enabled=True,
            dep_status="ready",
        )
    )
    db_session.commit()
    assert seed_initial_skill_versions(db_session.connection()) == 1
    assert seed_initial_skill_versions(db_session.connection()) == 0
    db_session.commit()
    (row,) = versions.list_versions(db_session, "legacy", include_files=True)
    assert (row.version, row.source, row.source_ref) == ("3.1.0", "import", "initial")
    assert row.extra_files == {"f": "1"}


def test_skills_stay_writable_without_the_history_table():
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from core.db.models import ContentBlock

    engine = sa.create_engine("sqlite://", poolclass=StaticPool)
    AdminSkill.__table__.create(engine)
    ContentBlock.__table__.create(engine)  # the capability revision listener writes here
    with sessionmaker(bind=engine)() as db:
        _skill(db)
        row = db.get(AdminSkill, "demo")
        row.skill_content = _content("second")
        db.commit()
        assert row.version == "1.0.0"
    engine.dispose()


def test_create_version_keeps_a_human_display_name(db_session):
    row = _skill(db_session)
    row.display_name = "演示技能"
    db_session.commit()
    versions.create_version(
        db_session,
        "demo",
        skill_content="---\nname: demo\ndescription: sharper\nversion: 1.0.0\n---\nbody\n",
        extra_files={},
        source="correction",
        source_ref=None,
        actor="a",
    )
    db_session.commit()
    assert (row.display_name, row.description) == ("演示技能", "sharper")
