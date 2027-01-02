"""Project file counts walk the linked folder's whole subtree from one children map."""

from __future__ import annotations

from core.foundation.infra.time import utc_now

import pytest
from sqlalchemy import event

from core.foundation.db.models import Artifact, Project, UserFolder
from core.workspace.projects.base import BaseProjectService


def _folder(db, folder_id, user_id, parent=None, *, deleted=False):
    db.add(
        UserFolder(
            folder_id=folder_id,
            user_id=user_id,
            parent_folder_id=parent,
            name=folder_id,
            deleted_at=utc_now() if deleted else None,
        )
    )


def _files(db, user_id, folder_id, n, *, deleted=False):
    for i in range(n):
        artifact_id = f"{folder_id}-{i}{'-del' if deleted else ''}"
        db.add(
            Artifact(
                artifact_id=artifact_id,
                user_id=user_id,
                user_folder_id=folder_id,
                type="document",
                title="t",
                filename=f"{artifact_id}.txt",
                size_bytes=1,
                mime_type="text/plain",
                storage_key="k",
                deleted_at=utc_now() if deleted else None,
            )
        )


def _project(db, project_id, owner, folder_id):
    db.add(
        Project(
            project_id=project_id,
            name=project_id,
            kind="personal",
            owner_user_id=owner,
            linked_folder_id=folder_id,
        )
    )


@pytest.fixture
def trees(db_session, alice):
    db, a = db_session, alice.user_id
    # A ─┬─ B ── C        F (unrelated root)
    #    ├─ D
    #    └─ E (deleted)
    for folder_id, parent in (("A", None), ("F", None), ("B", "A"), ("D", "A"), ("C", "B")):
        _folder(db, folder_id, a, parent)
        db.flush()
    _folder(db, "E", a, "A", deleted=True)
    db.flush()
    for folder_id, count in (("A", 1), ("B", 1), ("C", 2), ("D", 1), ("E", 3), ("F", 5)):
        _files(db, a, folder_id, count)
    _files(db, a, "C", 1, deleted=True)
    for project_id, folder_id in (("p_root", "A"), ("p_deep", "C"), ("p_none", None)):
        _project(db, project_id, a, folder_id)
    db.commit()
    return a


def test_list_visible_counts_nested_folders(db_session, trees):
    statements: list[str] = []
    engine = db_session.get_bind()

    def _record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        items, _ = BaseProjectService(db_session).list_visible(trees)
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    assert {it["project_id"]: it["file_count"] for it in items} == {
        "p_root": 5,  # A + B + C×2 + D; deleted folder E and deleted artifact excluded
        "p_deep": 2,
        "p_none": 0,
    }
    # One query for the folder names, one for the children map: not one per folder level.
    assert sum("user_folders" in s for s in statements) == 2
