"""The process-wide skill loader instance."""
from __future__ import annotations
from core.capabilities.skills import loader
from typing import Optional

global_loader: Optional[loader.MultiSourceSkillLoader] = None


def get_skill_loader(reset: bool = False) -> loader.MultiSourceSkillLoader:
    """Get the global MultiSourceSkillLoader instance.

    Args:
        reset: If True, recreate the loader (useful for testing).

    Returns:
        The global MultiSourceSkillLoader instance.
    """
    global global_loader
    if global_loader is None or reset:
        global_loader = loader.MultiSourceSkillLoader()
    from core.harness.run_overrides import current

    overrides = current()
    if overrides is not None and overrides.skills:
        # This run tries draft skills: serve them over the shared loader, for this run only.
        wrapped = overrides.cache.get("skill_loader")
        if wrapped is None or wrapped._base is not global_loader:
            from core.capabilities.skills.override_loader import OverrideSkillLoader

            wrapped = OverrideSkillLoader(global_loader, dict(overrides.skills))
            overrides.cache["skill_loader"] = wrapped
        return wrapped
    return global_loader
