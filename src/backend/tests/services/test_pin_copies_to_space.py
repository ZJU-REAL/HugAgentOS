"""Cloud ``pin_to_workspace`` deliverables also land in the user's file space.

My Space lists the space directory in object storage. Before, a pin only wrote an
Artifact row (the chat snapshot at ``artifacts/<id>``), so the delivered file never
appeared in My Space although uploads did.
"""
from core.db.models import Artifact
from core.files.artifacts.service import copy_deliverables_to_space, persist_artifacts
from core.files.spaces.files import SpaceFiles
from core.files.storage import get_storage
from core.projects.edition import ProjectScope
from tests.storage.project_fixtures import team  # noqa: F401 (fixture)


def _pinned(file_id, name="报告.docx", **extra):
    key = f"artifacts/{file_id}.docx"
    get_storage().upload_bytes(b"deliverable", key)
    return {"file_id": file_id, "name": name, "mime_type": "application/octet-stream",
            "size": 11, "storage_key": key, "url": f"/files/{file_id}",
            "tool_name": "pin_to_workspace", **extra}


def _deliver(db, items, scope=None):
    inserted = persist_artifacts(db, "alice", "alice", items, scope=scope, strict=True)
    return inserted, copy_deliverables_to_space(db, "alice", inserted, scope=scope)


def _names(db, space="personal", path=""):
    listed = SpaceFiles(db, "alice", get_storage()).list(space, path)
    return {entry["name"] for entry in listed["entries"] if not entry["is_directory"]}


def test_pin_without_project_lands_in_my_space_root(team):
    db, _ = team
    inserted, failures = _deliver(db, [_pinned("fid_a")])
    assert failures == []
    assert [item["file_id"] for item in inserted] == ["fid_a"]
    assert db.get(Artifact, "fid_a") is not None
    assert "报告.docx" in _names(db)
    data, _ = SpaceFiles(db, "alice", get_storage()).read("personal", "报告.docx")
    assert data == b"deliverable"


def test_taken_space_name_keeps_both_files(team):
    db, _ = team
    SpaceFiles(db, "alice", get_storage()).write("personal", "报告.docx", b"mine")
    _, failures = _deliver(db, [_pinned("fid_b")])
    assert failures == []
    assert {"报告.docx", "报告 (1).docx"} <= _names(db)
    data, _ = SpaceFiles(db, "alice", get_storage()).read("personal", "报告.docx")
    assert data == b"mine"


def test_repin_does_not_copy_twice(team):
    db, _ = team
    _deliver(db, [_pinned("fid_c")])
    inserted, _ = _deliver(db, [_pinned("fid_c")])
    assert inserted == []
    assert "报告 (1).docx" not in _names(db)


def test_file_already_in_a_mounted_space_is_not_duplicated(team):
    db, _ = team
    _, failures = _deliver(db, [_pinned("fid_d", src_path="/workspace/myspace/alice/报告.docx")])
    assert failures == []
    assert "报告.docx" not in _names(db)


def test_desktop_local_mode_keeps_references_only(team, monkeypatch):
    db, _ = team
    monkeypatch.setattr("core.config.local_mode.local_mode_enabled", lambda: True)
    _, failures = _deliver(db, [_pinned("fid_e")])
    assert failures == []
    assert "报告.docx" not in _names(db)


def test_team_project_pin_lands_in_project_folder(team):
    db, project = team
    scope = ProjectScope(project_id=project.project_id, kind="team",
        root_folder_id=project.linked_team_folder_id, folder_name="Shared", team_id="t")
    _, failures = _deliver(db, [_pinned("fid_f", name="纪要.docx")], scope=scope)
    assert failures == []
    assert "纪要.docx" in _names(db, "team:t", "Shared")
    assert "纪要.docx" not in _names(db)
