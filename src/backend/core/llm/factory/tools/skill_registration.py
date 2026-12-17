"""Agent assembly phase: skill registration. """

from __future__ import annotations

import asyncio
import os

from core.llm.factory.request import AgentRequest
from core.llm.factory.selection import capabilities as factory_capabilities
from core.db.threads import run_db
from core.capabilities.skills.store.index import lists_from_metadata, runtime_loaders


async def skill_registration(
    request: AgentRequest, *, _api_scope, _eval_scope, _log, _prepared_capabilities, loader, toolkit
):
    skill_ids_to_register = request.enabled_skill_ids
    if skill_ids_to_register is None:
        skill_ids_to_register = await run_db(factory_capabilities.effective_main_available_skills)
        # The fallback resolves from the static catalog, which today carries no
        # evolution-authored ids — but the exposure gate is applied here anyway
        # rather than relying on that. A gate that only covers the paths we
        # happened to think of is not a gate.
        skill_ids_to_register = await run_db(factory_capabilities.filter_skill_ids_for_user,
            skill_ids_to_register, request.current_user_id
        )
    # Note: a subagent's (user_agent) enabled_skill_ids is always a list ([]
    # when unconfigured) and never hits the None fallback above — i.e. "a
    # subagent with no skills configured has no skills"; strictly per its own
    # config, no inheriting the full catalog set.

    if _prepared_capabilities is not None:
        _prepared_capabilities.validate_selected_skills(skill_ids_to_register)
        loader = await asyncio.to_thread(_prepared_capabilities.skill_loader)

    allowed_skill_dirs: list[str] = []
    if not request.disable_tools and skill_ids_to_register:
        if _prepared_capabilities is None and lists_from_metadata(loader):
            # Server: list the skills from metadata. Their files are published to
            # object storage when written and mounted into the sandbox, so
            # registering one reads and writes nothing.

            registered = await asyncio.to_thread(runtime_loaders, loader, skill_ids_to_register)
            toolkit.skill_loaders.extend(registered)
            n = len(registered)
            # The file tool reads /workspace/skills/<id> for these ids.
            allowed_skill_dirs.extend(r.directory for r in registered)
        else:
            before = len(toolkit.skill_loaders)
            n = await asyncio.to_thread(loader.register_skills_to_toolkit, toolkit, skill_ids_to_register)
            # The folders the loaders were built on are this turn's allow-list.
            for registered in toolkit.skill_loaders[before:]:
                folder = getattr(registered, "directory", None)
                if folder and folder not in allowed_skill_dirs:
                    allowed_skill_dirs.append(folder)
        if n > 0:
            _log.info("Registered %d agent skills to toolkit", n)

    if (
        not request.disable_tools
        and _prepared_capabilities is None
        and _api_scope is None
        and _eval_scope is None
        and request.project_environment is None
        and lists_from_metadata(loader)
    ):
        # An unscoped turn may read every skill its user may (shared and own), even
        # with nothing registered yet, e.g. a skill of a plugin it loads later.
        from core.capabilities.constants import SKILL_VIEW_ROOT

        allowed_skill_dirs.append(SKILL_VIEW_ROOT)

    if _prepared_capabilities is not None:
        # File tools may read exactly this run's revisions, never the entire
        # capability root (which contains other accounts and business data).
        allowed_skill_dirs = [
            os.path.realpath(loader.get_skill_dir(name)) for name in (skill_ids_to_register or [])
        ]

    return (
        allowed_skill_dirs,
        loader,
        skill_ids_to_register,
    )
