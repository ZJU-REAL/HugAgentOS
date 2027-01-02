"""Assembly stage: register the enabled skills and the folders they are read from."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from core.agent.assembly.request import AgentRequest
from core.agent.assembly.scope import AssemblyScope, logger
from core.agent.assembly.selection import capabilities
from core.agent.assembly.tools.assembled import AssembledTools
from core.capabilities.constants import SKILL_VIEW_ROOT
from core.capabilities.skills.store.index import lists_from_metadata, runtime_loaders
from core.foundation.db.threads import run_db


async def skill_registration(
    request: AgentRequest, scope: AssemblyScope, prepared: Any, tools: AssembledTools
) -> None:
    """Give the agent its skills.

    Reads the request's enabled skills (the catalog's when it names none) and the desktop's
    frozen files. Writes ``tools.skill_ids``, their loaders and the folders the file tools
    may read (``skill_dirs``).
    """
    # Note: a subagent's (user_agent) enabled_skill_ids is always a list ([]
    # when unconfigured) and never hits the None fallback — i.e. "a
    # subagent with no skills configured has no skills"; strictly per its own
    # config, no inheriting the full catalog set.
    if request.enabled_skill_ids is not None:
        tools.skill_ids = request.enabled_skill_ids
    else:
        # The fallback resolves from the static catalog, which today carries no
        # evolution-authored ids — but the exposure gate is applied here anyway
        # rather than relying on that. A gate that only covers the paths we
        # happened to think of is not a gate.
        tools.skill_ids = await run_db(
            capabilities.filter_skill_ids_for_user,
            await run_db(capabilities.effective_main_available_skills),
            request.current_user_id,
        )
    if prepared is not None:
        prepared.validate_selected_skills(tools.skill_ids)
        tools.loader = await asyncio.to_thread(prepared.skill_loader)

    listed_by_server = prepared is None and lists_from_metadata(tools.loader)
    if not request.disable_tools and tools.skill_ids:
        count = await _register(tools, from_metadata=listed_by_server)
        if count > 0:
            logger.info("Registered %d agent skills to toolkit", count)

    if prepared is not None:
        # File tools may read exactly this run's revisions, never the entire
        # capability root (which contains other accounts and business data).
        tools.skill_dirs = [
            os.path.realpath(tools.loader.get_skill_dir(name)) for name in tools.skill_ids
        ]
    elif (
        not request.disable_tools
        and scope.for_account
        and request.project_environment is None
        and listed_by_server
    ):
        # An unscoped turn may read every skill its user may (shared and own), even
        # with nothing registered yet, e.g. a skill of a plugin it loads later.
        tools.skill_dirs.append(SKILL_VIEW_ROOT)


async def _register(tools: AssembledTools, *, from_metadata: bool) -> int:
    """Register the skills; the folders their loaders read become this turn's allow-list."""
    if from_metadata:
        # Server: list the skills from metadata. Their files are published to
        # object storage when written and mounted into the sandbox, so
        # registering one reads and writes nothing.
        registered = await asyncio.to_thread(runtime_loaders, tools.loader, tools.skill_ids)
        tools.native.skill_loaders.extend(registered)
        # The file tool reads /workspace/skills/<id> for these ids.
        tools.skill_dirs.extend(loader.directory for loader in registered)
        return len(registered)
    before = len(tools.native.skill_loaders)
    count = await asyncio.to_thread(
        tools.loader.register_skills_to_toolkit, tools.native, tools.skill_ids
    )
    for loader in tools.native.skill_loaders[before:]:
        folder = getattr(loader, "directory", None)
        if folder and folder not in tools.skill_dirs:
            tools.skill_dirs.append(folder)
    return count
