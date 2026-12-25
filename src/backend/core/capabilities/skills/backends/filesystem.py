"""Filesystem-based skill backend."""

from __future__ import annotations

from pathlib import Path
from typing import List

from core.capabilities.constants import SKILL_MD_NAME
from core.capabilities.skills.backends.protocol import SkillFileInfo


class FilesystemBackend:
    """Loads skills from a directory of <skill-id>/SKILL.md folders."""

    _TEXT_EXTENSIONS = {
        ".md", ".txt", ".json", ".py", ".yaml", ".yml", ".toml", ".cfg",
        ".ini", ".csv", ".xml", ".html", ".css", ".js", ".ts", ".sh", ".conf",
        ".cs", ".csproj", ".sln", ".slnx", ".props", ".targets", ".rels",
    }

    def __init__(self, root_dir: str | Path, source_name: str, priority: int = 0):
        self._root_dir = Path(root_dir).expanduser().resolve()
        self._source_name = source_name
        self._priority = priority

    @property
    def source_name(self) -> str:
        return self._source_name

    @property
    def priority(self) -> int:
        return self._priority

    def list_skill_files(self) -> List[SkillFileInfo]:
        if not self._root_dir.is_dir():
            return []
        return [
            SkillFileInfo(
                skill_id=sf.parent.name, file_path=sf,
                source_name=self._source_name, priority=self._priority,
            )
            for sf in sorted(self._root_dir.glob(f"*/{SKILL_MD_NAME}"))
            if sf.is_file()
        ]

    def read_skill_file(self, skill_id: str) -> str:
        skill_path = self._root_dir / skill_id / SKILL_MD_NAME
        if not skill_path.exists():
            raise FileNotFoundError(f"Skill not found: {skill_id} at {skill_path}")
        return skill_path.read_text(encoding="utf-8")

    def get_extra_files(self, skill_id: str) -> dict:
        skill_dir = self._root_dir / skill_id
        if not skill_dir.is_dir():
            return {}
        result: dict = {}
        for path in sorted(skill_dir.rglob("*")):
            if not path.is_file() or path.name == SKILL_MD_NAME:
                continue
            suffix = path.suffix.lower() or (path.name.lower() if path.name.startswith(".") else "")
            if suffix not in self._TEXT_EXTENSIONS:
                continue
            try:
                result[str(path.relative_to(skill_dir))] = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
        return result

    def exists(self, skill_id: str) -> bool:
        return (self._root_dir / skill_id / SKILL_MD_NAME).is_file()
