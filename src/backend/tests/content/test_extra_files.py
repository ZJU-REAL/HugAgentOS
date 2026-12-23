"""Files shipped beside SKILL.md: which ones each skill source hands to the agent."""

from core.capabilities.skills.backends.database import DatabaseBackend
from core.capabilities.skills.backends.filesystem import FilesystemBackend
from core.db.models import AdminSkill


def test_skill_folder_exposes_text_files_only(tmp_path):
    skill = tmp_path / "my-skill"
    (skill / "templates").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: my-skill\n---\n")
    (skill / "config.json").write_text('{"key": "value"}')
    (skill / "templates" / "report.md").write_text("# Report")
    (skill / "binary.png").write_bytes(b"\x89PNG")
    backend = FilesystemBackend(root_dir=str(tmp_path), source_name="test")
    assert backend.get_extra_files("my-skill") == {
        "config.json": '{"key": "value"}',
        "templates/report.md": "# Report",
    }
    assert backend.get_extra_files("missing") == {}


def test_database_skill_exposes_its_stored_files(db_session, monkeypatch):
    for skill_id, files in (("with-files", {"data.csv": "a,b"}), ("without", None)):
        fields = {"skill_content": "# Skill", "display_name": skill_id, "description": "test"}
        db_session.add(AdminSkill(skill_id=skill_id, extra_files=files, **fields))
    db_session.commit()
    backend = DatabaseBackend()
    monkeypatch.setattr(backend, "_get_session_and_model", lambda: (lambda: db_session, AdminSkill))
    assert backend.get_extra_files("with-files") == {"data.csv": "a,b"}
    assert backend.get_extra_files("without") == backend.get_extra_files("missing") == {}
