"""The process-wide skill loader instance."""
from __future__ import annotations

from typing import Optional

from core.capabilities.skills.loading import loader
from core.capabilities.skills.loading.draft_loader import OverrideSkillLoader
from core.foundation.harness.run_overrides import current

global_loader: Optional[loader.MultiSourceSkillLoader] = None


def get_skill_loader(reset: bool = False) -> loader.MultiSourceSkillLoader:
    """The global loader (recreated with ``reset``), wrapped when this run overrides skills."""
    global global_loader
    if global_loader is None or reset:
        global_loader = loader.MultiSourceSkillLoader()

    overrides = current()
    if overrides is not None and overrides.skills:
        # This run tries draft skills: serve them over the shared loader, for this run only.
        wrapped = overrides.cache.get("skill_loader")
        if wrapped is None or wrapped._base is not global_loader:
            wrapped = OverrideSkillLoader(global_loader, dict(overrides.skills))
            overrides.cache["skill_loader"] = wrapped
        return wrapped
    return global_loader
