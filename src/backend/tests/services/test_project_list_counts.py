"""The project list counts files over each project's folder tree without a query per project."""

import pytest
from core.foundation.db.models import Artifact, Project, UserFolder, UserShadow
from core.foundation.infra.time import utc_now
from core.workspace.projects.base import BaseProjectService
from sqlalchemy import event


def _services():
    from core.workspace.projects.edition import ProjectService

    return list(dict.fromkeys((BaseProjectService, ProjectService)))  # the same class in CE


@pytest.mark.parametrize("service", _services(), ids=lambda cls: cls.__name__)
def test_counts_cover_subfolders_and_do_not_grow_with_projects(db_session, service):
    db = db_session
    db.add_all([UserShadow(user_id="u", username="u"), UserShadow(user_id="other", username="o")])
    db.flush()

    def artifact(ident, folder, user="u", **fields):
        db.add(
            Artifact(
                artifact_id=ident,
                user_id=user,
                user_folder_id=folder,
                type="document",
                title=ident,
                filename=ident,
                size_bytes=1,
                mime_type="text/plain",
                storage_key=ident,
                storage_url="",
                **fields,
            )
        )

    def queries_for(count):
        statements = []
        listen = lambda *args: statements.append(args[2])  # noqa: E731
        event.listen(db.get_bind(), "before_cursor_execute", listen)
        listed, total = service(db).list_visible("u")
        event.remove(db.get_bind(), "before_cursor_execute", listen)
        assert total == count
        return {item["project_id"]: item["file_count"] for item in listed}, len(statements)

    now = utc_now()
    for index in range(12):
        db.add(UserFolder(folder_id=f"f{index}", user_id="u", name=f"n{index}"))
        db.add(
            UserFolder(
                folder_id=f"f{index}s", user_id="u", name="sub", parent_folder_id=f"f{index}"
            )
        )
        db.flush()
        db.add(
            Project(
                project_id=f"p{index}",
                name=f"p{index}",
                kind="personal",
                owner_user_id="u",
                linked_folder_id=f"f{index}",
                created_at=now,
                updated_at=now,
                last_activity_at=now,
            )
        )
        for number in range(index):
            artifact(f"a{index}-{number}", f"f{index}s" if number % 2 else f"f{index}")
        if index == 0:
            db.commit()
            _, few = queries_for(1)
    artifact("gone", "f3", deleted_at=now)
    db.commit()
    counts, many = queries_for(12)
    assert counts == {f"p{index}": index for index in range(12)} and many == few
