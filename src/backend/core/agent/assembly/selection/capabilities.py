"""Which skills, MCP servers and knowledge bases a user may use, and the ambient defaults."""

from __future__ import annotations

import logging
from typing import Optional

import core.capabilities.catalog.switches as catalog
from core.agent.assembly.capability_selection import merged
from core.capabilities.plugins.packaging.sources import component_keys
from core.capabilities.skills.loading import loader_factory
from core.capabilities.skills.store.sources import builtin_ids
from core.evolution.release import exposure
from core.foundation.db import engine as db_engine
from core.foundation.db.models import AdminSkill, InstalledPlugin
from core.foundation.db.threads import run_db
from core.foundation.harness.registry import host_identity, run_capabilities
from core.foundation.harness.registry.reading import filter_accessible_kb_ids
from core.foundation.infra.failures import record_best_effort_failure

logger = logging.getLogger(__name__)


def device_available_skill_ids(
    skill_ids: list[str], *, plugin_ids: list[str], user_id: Optional[str]
) -> list[str]:
    """把一批绑定技能收敛到本设备真正可用的集合。

    在桌面能力层启用时（双端 / 本机模式），一个智能体可能绑定了本账号在此设备上并未拥有
    的云端技能（如别的插件/范围里的技能）。云端才是能力真源：先按需准备这批技能里属于当前
    账号的云端条目，再只保留解析器能选出的（已就绪、无冲突）名字。拿不到的绑定技能被丢弃，
    智能体用可用技能照常运行，而不是整轮硬失败。非能力层部署原样返回。
    """
    if not skill_ids or not run_capabilities.has_run_capabilities():
        return skill_ids
    try:
        run_capabilities.ensure_cloud_ready(user_id, skill_keys=skill_ids, plugin_keys=plugin_ids)
        available = set(
            run_capabilities.filter_available_names(
                skill_ids, user_id=host_identity.current_local_user_id()
            )
        )
    except Exception as exc:  # noqa: BLE001 — 解析失败时不放大成整轮失败，退回原始集合
        logger.warning("[factory] device skill availability filter failed: %s", exc)
        return skill_ids
    dropped = [sid for sid in skill_ids if sid not in available]
    if dropped:
        logger.info("[factory] agent bound skills unavailable on this device, skipped: %s", dropped)
    return [sid for sid in skill_ids if sid in available]


def filter_skill_ids_for_user(skill_ids: list[str], user_id: Optional[str]) -> list[str]:
    """Strip out skill ids this user must not load.

    Two independent rules, applied at the one choke point every agent (main,
    sub-agent) passes through:

    1. **Ownership.** Kept: public skills (``owner_user_id`` empty, including
       filesystem/built-in skills absent from ``admin_skills``) + the user's own
       private skills. Dropped: other users' private skills.
    2. **Release exposure.** An evolution-authored skill is only loadable once
       its release actually reaches this user — ``active``, or ``canary`` with the
       user in the bucket. A ``shadow`` release reaches nobody. Without this the
       release ladder was decorative: a materialised skill was a global public
       row, so a ``risk_tier=high`` capability the system wrote about itself went
       to every user at once.
    """
    if not skill_ids:
        return skill_ids
    try:
        with db_engine.SessionLocal() as db:
            owned = dict(
                db.query(AdminSkill.skill_id, AdminSkill.owner_user_id)
                .filter(
                    AdminSkill.skill_id.in_(skill_ids),
                    AdminSkill.owner_user_id.isnot(None),
                )
                .all()
            )
            allowed = [sid for sid in skill_ids if owned.get(sid) in (None, user_id)]
            return exposure.filter_skill_ids(allowed, user_id=user_id or "", db=db)
    except Exception:
        # Without the database nobody can tell whose skill it is or whether its release
        # reached this user, so only the skills shipped with the product are kept.
        logger.exception("[factory] skill ownership could not be read; private skills withheld")
        shipped = builtin_ids()
        return [sid for sid in skill_ids if sid in shipped]


def filter_kb_ids_for_user(kb_ids: list[str], user_id: Optional[str]) -> list[str]:
    """Strip out KB ids the current user has no access to (local + external collections), preventing unauthorized ids passed in from the frontend.

    Single source of truth ``features.knowledge.edition``: public KBs are visible
    to everyone, private KBs to their owner, and scoped-visibility KBs per
    grant. On failure, fall back to returning the input unchanged (this doesn't
    escalate permissions — it only avoids hurting availability, and the
    downstream retrieve's authorization intercepts again).
    """
    if not kb_ids or not user_id:
        return kb_ids
    try:
        with db_engine.SessionLocal() as db:
            return filter_accessible_kb_ids(db, str(user_id), kb_ids)
    except Exception:
        return kb_ids


def expand_plugin_bindings(
    plugin_ids: list[str], *, user_id: Optional[str] = None
) -> tuple[list[str], list[str]]:
    """Expand bound plugin install_ids into (skill id list, MCP server id list).

    Takes each plugin's bundled skills / mcp from
    ``InstalledPlugin.component_ids``. Returns empty on failure — best-effort,
    never blocks agent construction.
    """
    if not plugin_ids:
        return [], []
    skills: list[str] = []
    mcp: list[str] = []
    try:
        with db_engine.SessionLocal() as db:
            rows = (
                db.query(InstalledPlugin).filter(InstalledPlugin.install_id.in_(plugin_ids)).all()
            )
            for r in rows:
                cids = r.component_ids or {}
                skills.extend(component_keys(cids, "skills"))
                mcp.extend(component_keys(cids, "mcp"))
    except Exception:  # noqa: BLE001
        skills, mcp = [], []
    if run_capabilities.has_run_capabilities():
        cloud_skills, cloud_mcp = run_capabilities.cloud_binding_ids(plugin_ids, user_id=user_id)
        skills.extend(cloud_skills)
        mcp.extend(cloud_mcp)
    return list(dict.fromkeys(skills)), list(dict.fromkeys(mcp))


def effective_main_available_skills() -> list[str]:
    """Resolve main-agent skills from currently enabled catalog skills."""

    has_device = run_capabilities.has_run_capabilities()

    def available(names):
        if not has_device:
            return names
        return run_capabilities.filter_available_names(
            names, user_id=host_identity.current_local_user_id()
        )

    enabled_ids = [
        sid for sid in catalog.get_enabled_ids("skills") if isinstance(sid, str) and sid.strip()
    ]
    if enabled_ids:
        return available(enabled_ids)

    # On the server, an empty default catalog means no ambient skills. The
    # loader also knows installed-but-disabled skills for explicit selection.
    if not has_device:
        return []

    try:
        loader = loader_factory.get_skill_loader()
        discovered = sorted(loader.load_all_metadata().keys())
        if discovered:
            return available(discovered)
    except Exception as fallback_error:
        record_best_effort_failure(
            "core.agent.assembly.selection.capabilities:_effective_main_available_skills",
            fallback_error,
        )

    return []


def default_mcp_ids() -> list[str]:
    """The catalog's enabled MCPs: the ambient set for a request that names none."""
    return [item for item in catalog.get_enabled_ids("mcp") if isinstance(item, str)]


async def skill_ids_or_defaults(request) -> list[str]:
    """A copy of the request's skill list, or the main agent's ambient skills.

    The catalog behind both defaults refreshes from disk (and, with object
    storage, the database) when its cache expires, so they resolve through
    ``run_db``.
    """
    if isinstance(request.enabled_skill_ids, list):
        return list(request.enabled_skill_ids)
    return await run_db(effective_main_available_skills)


async def mcp_ids_or_defaults(request) -> list[str]:
    """A copy of the request's MCP list, or the catalog's enabled MCPs."""
    if isinstance(request.enabled_mcp_ids, list):
        return list(request.enabled_mcp_ids)
    return await run_db(default_mcp_ids)


async def enable_skills(request, skill_ids: list[str]) -> None:
    """Add skills to the request's list (its ambient defaults when it names none)."""
    request.enabled_skill_ids = merged(await skill_ids_or_defaults(request), skill_ids)


async def enable_mcps(request, mcp_ids: list[str]) -> None:
    """Add MCP servers to the request's list (the catalog's when it names none)."""
    request.enabled_mcp_ids = merged(await mcp_ids_or_defaults(request), mcp_ids)


def mcp_ids_bound_to_skills(skill_ids: list[str]) -> list[str]:
    """Collect explicit MCP bindings declared by enabled skills."""
    if not skill_ids:
        return []
    try:
        metadata = loader_factory.get_skill_loader().load_all_metadata()
    except Exception:
        return []
    result: list[str] = []
    for skill_id in skill_ids:
        item = metadata.get(skill_id)
        if item is None:
            continue
        for server_id in item.mcp_server_ids or []:
            if server_id and server_id not in result:
                result.append(server_id)
    return result
