"""Register skills for a run from metadata alone: no skill file is read or written.

The system prompt lists each skill's name, description and directory. The
description is the one in its SKILL.md frontmatter (as before), taken from the
loader, which reads the database's small columns and SKILL.md text but never the
attachments. The directory is the sandbox path
``/workspace/skills/<id>``; the files are already there through the mount.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from agentscope.skill import Skill, SkillLoaderBase
from core.capabilities.skills.local_folders import model_facing_skill_dir
from core.capabilities.skills.store import publish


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
    return (
        publish.uses_published_skills()
        and getattr(loader, "capability_run", None) is None
        and not hasattr(loader, "draft_dir")
        and hasattr(loader, "prompt_description")
    )


def model_facing_directory(loader: Any, skill_id: str) -> Optional[str]:
    """Where the model reads a known skill from, or None when the skill has no directory.

    A skill listed from metadata sits at its mounted path: asking the loader for a real
    directory would download every file of the skill to this process for nothing.
    """
    if lists_from_metadata(loader):
        return model_facing_skill_dir(skill_id, "")
    real = loader.get_skill_dir(skill_id)
    return model_facing_skill_dir(skill_id, real) if real else None


def runtime_loaders(loader: Any, skill_ids: Iterable[str]) -> list[IndexedSkillLoader]:
    """Loaders for the skills of ``skill_ids`` that exist and declare a description."""
    metadata = loader.load_all_metadata()
    out = []
    for skill_id in skill_ids:
        if skill_id not in metadata:
            continue
        description = loader.prompt_description(skill_id)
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
