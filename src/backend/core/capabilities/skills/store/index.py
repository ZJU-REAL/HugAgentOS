"""Register skills for a run from metadata alone: no skill file is read or written.

The system prompt lists each skill's name, description and directory. The
description is the one in its SKILL.md frontmatter (as before), taken from the
loader's metadata map, which reads the database's small columns and SKILL.md
text but never the attachments. The directory is the sandbox path
``/workspace/skills/<id>``; the files are already there through the mount.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from agentscope.skill import Skill, SkillLoaderBase


class IndexedSkillLoader(SkillLoaderBase):
    """One registered skill, listed from metadata."""

    def __init__(self, skill: Skill) -> None:
        self.runtime_name = skill.name
        self.directory = skill.dir
        self.capability_run = None
        self._skill = skill

    async def list_skills(self):
        return [self._skill]


def lists_from_metadata(loader: Any) -> bool:
    """Whether this run's skills are listed from metadata: a server run without
    draft overrides or a desktop capability run."""
    from core.capabilities.skills.store.publish import uses_published_skills

    return (
        uses_published_skills()
        and getattr(loader, "capability_run", None) is None
        and not hasattr(loader, "draft_dir")
        and hasattr(loader, "_backend")
    )


def _description(loader: Any, skill_id: str) -> Optional[str]:
    info = loader._backend.get_skill_info(skill_id)
    if info is None:
        return None
    metadata = info.metadata or {}
    if "prompt_description" in metadata:
        return metadata["prompt_description"]
    from core.capabilities.skills.backends.database import prompt_description

    try:
        text = info.content if info.content is not None else info.file_path.read_text(encoding="utf-8")
    except OSError:
        return None
    return prompt_description(text)


def runtime_loaders(loader: Any, skill_ids: Iterable[str]) -> list[IndexedSkillLoader]:
    """Loaders for the skills of ``skill_ids`` that exist and declare a description."""
    from core.capabilities.skills.config import model_facing_skill_dir

    metadata = loader.load_all_metadata()
    out = []
    for skill_id in skill_ids:
        if skill_id not in metadata:
            continue
        description = _description(loader, skill_id)
        if not description:
            continue
        out.append(IndexedSkillLoader(Skill(
            name=skill_id,
            description=description,
            dir=model_facing_skill_dir(skill_id, ""),
            markdown="",
            updated_at=0.0,
        )))
    return out
