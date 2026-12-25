"""Backend protocol for skill storage abstraction."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol


@dataclass(frozen=True)
class SkillFileInfo:
    skill_id: str  # Folder name or derived from frontmatter
    file_path: Path  # Absolute path to SKILL.md (sentinel path for DB backend)
    source_name: str  # e.g. "built-in", "admin", "cloud"
    priority: int  # The higher one wins a conflict
    content: Optional[str] = None  # Non-None when content comes from DB (skips file I/O)
    metadata: Optional[Dict[str, Any]] = None  # Lightweight metadata without instructions
    is_database: bool = False  # Full content must be fetched from the owning DB backend
    origin: Optional[Dict[str, Any]] = None  # Store identity (install_id/profile/revision/hash)


class SkillBackendProtocol(Protocol):
    @property
    def source_name(self) -> str: ...

    @property
    def priority(self) -> int:
        """Conflict resolution: the higher priority wins."""
        ...

    def list_skill_files(self) -> List[SkillFileInfo]: ...

    def read_skill_file(self, skill_id: str) -> str:
        """The raw SKILL.md; raises FileNotFoundError when the skill does not exist."""
        ...
