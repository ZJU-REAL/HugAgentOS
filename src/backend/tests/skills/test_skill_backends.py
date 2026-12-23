"""FilesystemBackend and CompositeBackend skill discovery and priority merging."""

from __future__ import annotations

from pathlib import Path

from core.capabilities.skills.backends import CompositeBackend, FilesystemBackend
from extensions.paths import SKILLS_DIR

BUILTIN_DIR = SKILLS_DIR / "default"


def _write_skill(root: Path, skill_id: str, description: str, version: str = "1.0.0") -> None:
    skill_dir = root / skill_id
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {skill_id}\ndescription: {description}\nversion: {version}\n---\n"
        f"## Instructions\n- {description} instruction\n",
        encoding="utf-8",
    )


def _builtin_backend() -> FilesystemBackend:
    return FilesystemBackend(root_dir=BUILTIN_DIR, source_name="test-builtin", priority=0)


def test_filesystem_backend_lists_builtin_skills():
    skill_files = _builtin_backend().list_skill_files()

    skill_ids = {sf.skill_id for sf in skill_files}
    assert {"capability-guide-brief", "officecli-docx"} <= skill_ids
    for info in skill_files:
        assert info.source_name == "test-builtin"
        assert info.priority == 0
        assert info.file_path.name == "SKILL.md"


def test_filesystem_backend_tolerates_missing_root(tmp_path):
    backend = FilesystemBackend(root_dir=tmp_path / "missing", source_name="test-missing")
    assert backend.list_skill_files() == []
    assert not backend.exists("any-skill")


def test_composite_backend_merges_disjoint_sources(tmp_path):
    _write_skill(tmp_path / "source1", "skill-a", "Skill A")
    _write_skill(tmp_path / "source2", "skill-b", "Skill B")
    composite = CompositeBackend(
        [
            FilesystemBackend(tmp_path / "source1", "source1", priority=10),
            FilesystemBackend(tmp_path / "source2", "source2", priority=20),
        ]
    )

    assert {sf.skill_id for sf in composite.list_skill_files()} == {"skill-a", "skill-b"}
    assert "Skill A" in composite.read_skill_file("skill-a")
    assert "Skill B" in composite.read_skill_file("skill-b")
