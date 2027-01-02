"""Resolve explicit skill, connector and plugin invocation selections."""

from dataclasses import dataclass, field
from typing import Any, List, Optional

from core.capabilities.catalog.resolver import resolve_explicit_runtime_capabilities
from core.capabilities.plugins.packaging.sources import component_keys
from core.capabilities.skills.installation import compute_install_id
from core.chat.schemas import ChatRequest
from core.foundation.db.models import AdminSkill, InstalledPlugin
from core.foundation.harness.capability_errors import CapabilityError
from core.foundation.harness.registry import device_catalog, run_capabilities
from core.foundation.infra.logging import get_logger
from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = get_logger(__name__)


def _ids(raw: Any) -> List[str]:
    return list(
        dict.fromkeys(
            str(item).strip() for item in (raw or []) if isinstance(item, str) and item.strip()
        )
    )


@dataclass(frozen=True)
class _Plugin:
    """The selected plugin's components, from the authoritative installation record."""

    install_id: str
    name: Optional[str]
    skill_ids: List[str] = field(default_factory=list)
    mcp_ids: List[str] = field(default_factory=list)


def _selected_plugin(db: Session, request: ChatRequest, user_id: str) -> _Plugin:
    installed = (
        db.query(InstalledPlugin).filter(InstalledPlugin.install_id == request.plugin_id).first()
    )
    if installed is None:
        return _cloud_plugin(request.plugin_id, user_id)
    if installed.owner_user_id is not None and installed.owner_user_id != user_id:
        raise HTTPException(status_code=403, detail="无法访问该插件，可能已卸载")
    component_ids = installed.component_ids or {}
    return _Plugin(
        install_id=request.plugin_id,
        name=str(installed.name or installed.slug or request.plugin_name or "插件"),
        skill_ids=component_keys(component_ids, "skills"),
        mcp_ids=component_keys(component_ids, "mcp"),
    )


def _cloud_plugin(plugin_id: str, user_id: str) -> _Plugin:
    """A plugin installed in the cloud account this desktop is signed in to."""
    try:
        found = (
            run_capabilities.cloud_plugin_selection(plugin_id, user_id=user_id)
            if run_capabilities.has_run_capabilities()
            else None
        )
    except CapabilityError as exc:
        raise HTTPException(status_code=409, detail="所选插件尚不可用，请检查能力中心状态") from exc
    if found is None:
        raise HTTPException(status_code=403, detail="无法访问该插件，可能已卸载")
    return _Plugin(found["install_id"], found["name"], found["skills"], found["mcp"])


def _own_skill_id(db: Session, skill_id: str, user_id: str) -> str:
    """The user's private installation of a skill when there is one, else the id as sent.

    A market skill may be installed globally and privately under a
    user-suffixed ID. When an API client selects the public entry name, bind
    the current user's own installation first so the selected content and
    authorization both refer to the same package.
    """
    private_id = compute_install_id(skill_id, user_id)
    owned = db.query(AdminSkill.skill_id).filter(
        AdminSkill.skill_id == private_id, AdminSkill.owner_user_id == user_id
    )
    return private_id if owned.first() is not None else skill_id


def _authorize_selection(
    db: Session, request: ChatRequest, user_id: str
) -> tuple[List[str], List[str]]:
    """The directly selected skill and connector this user may run."""
    skills, mcps, missing_skills, missing_mcps = resolve_explicit_runtime_capabilities(
        db, user_id, skill_ids=_ids([request.skill_id]), mcp_ids=_ids([request.connector_id])
    )
    if missing_skills or missing_mcps:
        logger.warning(
            "explicit capability denied user=%s skills=%s mcps=%s",
            user_id,
            missing_skills,
            missing_mcps,
        )
        # An owned desktop installation may be missing files or temporarily
        # disabled. Retain its selection for an explanatory answer, without
        # granting anything the resolver rejected. Foreign identities still fail.
        owned = (
            device_catalog.owned_identities(user_id)
            if run_capabilities.has_run_capabilities()
            else set()
        )
        rejected = [("skill", name) for name in missing_skills]
        rejected += [("mcp", name) for name in missing_mcps]
        if any(item not in owned for item in rejected):
            raise HTTPException(status_code=403, detail="显式选择的能力不可用或无权访问")
    return skills, mcps


def _authorize_plugin(db: Session, plugin: _Plugin, user_id: str) -> tuple[List[str], List[str]]:
    """The plugin components this user may run.

    The selection is kept even when none is usable, so the model can explain why;
    no component grant is added for one the resolver rejected.
    """
    skills, mcps, missing_skills, missing_mcps = resolve_explicit_runtime_capabilities(
        db, user_id, skill_ids=plugin.skill_ids, mcp_ids=plugin.mcp_ids
    )
    if missing_skills or missing_mcps:
        logger.info(
            "explicit plugin partially available plugin=%s skipped_skills=%s skipped_mcps=%s",
            plugin.install_id,
            missing_skills,
            missing_mcps,
        )
    return skills, mcps


def resolve_explicit_capability_invocation(
    db: Session,
    request: ChatRequest,
    user_id: str,
) -> ChatRequest:
    """Validate and expand capabilities explicitly selected for this turn.

    Personal catalog switches only control default assembly. Explicit ``/``
    and ``+`` selections may therefore use an installed capability even when
    its enabled switch is off, but cannot cross ownership, missing-installation,
    or dependency-readiness boundaries.

    Clients submit only stable selection IDs; plugin component lists always
    come from the server-side installation record.
    """
    plugin = _selected_plugin(db, request, user_id) if request.plugin_id else None
    if plugin is not None:
        request = request.model_copy(update={"plugin_id": plugin.install_id})
    if request.skill_id:
        own_id = _own_skill_id(db, request.skill_id, user_id)
        request = request.model_copy(update={"skill_id": own_id})

    skills, mcps = _authorize_selection(db, request, user_id)
    plugin_skills: List[str] = []
    plugin_mcps: List[str] = []
    if plugin is not None:
        plugin_skills, plugin_mcps = _authorize_plugin(db, plugin, user_id)
        skills = _ids([*skills, *plugin_skills])
        mcps = _ids([*mcps, *plugin_mcps])

    selected_skill = str(request.skill_id or "").strip()
    resolved = request.model_copy(
        update={"plugin_name": plugin.name if plugin is not None else request.plugin_name}
    )
    resolved._resolved_skill_ids = [skill_id for skill_id in skills if skill_id != selected_skill]
    resolved._resolved_mcp_ids = mcps
    resolved._resolved_plugin_skill_ids = plugin_skills
    resolved._resolved_plugin_mcp_ids = plugin_mcps
    return resolved
