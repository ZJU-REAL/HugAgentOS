"""Progressive plugin runtime: desktop resolution."""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Collection, List, Optional

from core.capabilities.constants import LOCAL_PROFILE
from core.capabilities.plugins.progressive_loading import models as plugin_runtime_models
from core.capabilities.plugins.progressive_loading import resolution as plugin_resolution
from core.foundation.harness.capability_errors import (
    CapabilityError,
    IntegrityFailed,
    PackageMissing,
)
from features.desktop.bridge import bundles as desktop_cloud_bundles
from features.desktop.bridge import identity as bridge_identity
from features.desktop.capabilities import device_catalog, registry, skill_account, skills
from features.desktop.capabilities.dependency import Context, Inspector, _identifier
from features.desktop.capabilities.local_plugin_runtime import enabled_for
from features.desktop.capabilities.plugins import enabled_cloud_skill_intents
from features.desktop.capabilities.preparation import ensure_cloud_ready

logger = logging.getLogger(__name__)


def prepare_desktop_plugin_skill_defaults(user_id, skill_ids):
    """Include enabled cloud plugin intentions before ready-only skill filtering."""
    selected = set(skill_ids) | enabled_cloud_skill_intents(user_id)
    ensure_cloud_ready(user_id, skill_keys=sorted(selected))
    return skills.filter_available_names(sorted(selected), user_id=user_id)


@dataclass
class _Selection:
    """What one run may use, and the device registry snapshot its plugins are judged on."""

    user_id: str
    skills: set
    mcp: set
    plugin_ids: Optional[Collection[str]]
    bindings: dict
    installations: dict

    def reload_installations(self) -> None:
        self.installations = {row.install_id: row for row in registry.list_installations(include_removed=True)}


@dataclass
class _Inspected:
    """A plugin whose definition closure is usable in this run."""

    plugin: plugin_runtime_models.DeferredPlugin
    aliases: set


def _aliases(row) -> set:
    return {row.install_id, row.key, row.payload.get("cloud_install_id"), row.payload.get("db_install_id")}


def _component_names(components, kind) -> set:
    return {_identifier(x) if isinstance(x, dict) else str(x) for x in components.get(kind, [])}


def _candidate_rows(selection: _Selection, profile) -> list:
    """The user's enabled plugin installations that the run's selection does not exclude."""
    # Cloud projections and explicitly owned local packages are both valid.
    # Legacy shared local bundles must stay hidden in hybrid mode: their MCP
    # endpoints belong to a different execution plane.
    hybrid = device_catalog.active() and profile

    def usable(row) -> bool:
        if row.kind != "plugin" or row.state == "removed":
            return False
        if row.profile_id not in (LOCAL_PROFILE, profile) or not row.enabled:
            return False
        owner = row.payload.get("owner_user_id")
        if owner not in (None, "", selection.user_id):
            return False
        if hybrid and row.profile_id == LOCAL_PROFILE and owner != selection.user_id:
            return False
        if not enabled_for(row, selection.user_id):
            return False
        return selection.plugin_ids is None or bool(_aliases(row).intersection(selection.plugin_ids))

    return [row for row in selection.installations.values() if usable(row)]


def _ensure_prepared(row, selection: _Selection, unavailable_skill_ids: set):
    """``row`` with its definition files in place; None when this run does without it."""
    if row.ready:
        return row
    # A fresh manifest contains intentions, not definition files. Prepare
    # only a definition whose components are selected in this run.
    advertised = row.payload.get("components") or {}
    skill_ids = _component_names(advertised, "skills") & selection.skills
    if selection.plugin_ids is None and not (skill_ids or _component_names(advertised, "mcp") & selection.mcp):
        return None
    results = desktop_cloud_bundles.prepare(bridge_identity.get_state(), [row.install_id])
    if not results or not results[0]["ok"]:
        unavailable_skill_ids.update(skill_ids)
        return None
    selection.reload_installations()
    return selection.installations.get(row.install_id)


def _require_selected_dependencies(row, report, selection: _Selection) -> None:
    """Errors under components this run did not select do not count against the plugin."""
    def unselected(part: str) -> bool:
        kind, name = part.split(":", 1)[0], part.split(":")[-1]
        return (kind == "skill" and name not in selection.skills) or (kind == "mcp" and name not in selection.mcp)

    for error in report["errors"]:
        if not any(unselected(part) for part in error["dependency_chain"]):
            raise PackageMissing(
                "plugin definition dependencies are not ready",
                ref=row.install_id,
                details={"dependency": error},
            )


def _definition_nodes(report, selection: _Selection) -> List[dict]:
    """The plugin and agent definitions of the closure, unchanged since they were installed."""
    nodes = [node for node in report["nodes"] if node["kind"] in ("plugin", "agent")]
    for node in nodes:
        inst = selection.installations.get(node["install_id"])
        expected = inst.payload.get("resolved_content_hash") or inst.content_hash
        if expected and expected != node["content_hash"]:
            raise IntegrityFailed("plugin definition changed", ref=node["install_id"])
    return nodes


def _inspect_plugin(row, selection: _Selection) -> Optional[_Inspected]:
    """Walk the plugin's definition closure; None when it brings nothing this run could use."""
    declared_skills, required_mcp = set(), set()

    def record_component(entry, required):
        if entry.get("kind") == "skill":
            declared_skills.add(_identifier(entry))
        if entry.get("kind") == "mcp" and required:
            required_mcp.add(_identifier(entry))
        return True

    inspector = Inspector(
        Context(
            user_id=selection.user_id,
            available_mcp=selection.mcp,
            bindings=selection.bindings,
            installations=selection.installations,
        ),
        on_visit=record_component,
    )
    inspector.visit({"kind": "plugin", "id": row.install_id}, row.profile_id)
    report = inspector.report()
    _require_selected_dependencies(row, report, selection)
    nodes = _definition_nodes(report, selection)
    if not (declared_skills & selection.skills or required_mcp):
        return None
    return _Inspected(
        plugin_runtime_models.DeferredPlugin(
            row.install_id,
            row.key,
            row.display_name or row.key,
            row.description or "",
            sorted(declared_skills & selection.skills),
            sorted(required_mcp & selection.mcp),
            capability_nodes=nodes,
            unavailable_mcp_ids=required_mcp - selection.mcp,
        ),
        _aliases(row),
    )


def _inspect_plugin_or_skip(row, selection: _Selection) -> Optional[_Inspected]:
    """一个装不起来的插件只是这一轮不出现，不牵连别的插件。"""
    try:
        return _inspect_plugin(row, selection)
    except (CapabilityError, OSError, ValueError):
        return None


def _inspect_all(rows, selection: _Selection) -> list:
    # Downloads happened serially before this. Workers share only the completed
    # detached registry snapshot, and each owns its walker and component-name sets.
    if os.name != "nt" or len(rows) < 8:
        return [_inspect_plugin_or_skip(row, selection) for row in rows]
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="cap-plugins") as pool:
        pending = [pool.submit(copy_context().run, _inspect_plugin_or_skip, row, selection) for row in rows]
        return [future.result() for future in pending]


def _add_unambiguous(plugin, eligible: List[plugin_runtime_models.DeferredPlugin]) -> None:
    """Namesakes get source-qualified selectors, so none of them is chosen silently."""
    namesakes = [other for other in eligible if other.slug == plugin.slug]
    if namesakes:
        for other in namesakes:
            other.slug = other.install_id
        plugin.slug = plugin.install_id
    eligible.append(plugin)


def _unprepared_skills(user_id, skill_ids) -> set:
    """Selected account skills that cannot be made ready on this device."""
    failed = set()
    for skill in sorted(skill_ids):
        try:
            ensure_cloud_ready(user_id, skill_keys=[skill])
        except (CapabilityError, OSError, ValueError):
            failed.add(skill)
    return failed


def resolve_desktop_progressive_plugins(
    *,
    user_id,
    enabled_skill_ids,
    enabled_mcp_ids,
    plugin_ids=None,
    activated_ids=(),
    invoked_skill_ids=(),
    invoked_mcp_ids=(),
):
    """Defer an authorized device plugin without changing the run's source selection."""
    profile = skill_account.current_account_profile() if skill_account.account_authorized_for(user_id) else None
    allowed_skills = set(enabled_skill_ids or [])
    result = plugin_runtime_models.ProgressiveResolution(
        unavailable_skill_ids=_unprepared_skills(user_id, allowed_skills)
    )
    selection = _Selection(
        user_id=user_id,
        skills=allowed_skills,
        mcp=set(enabled_mcp_ids or []),
        plugin_ids=plugin_ids,
        bindings={
            name: {"install_id": candidate.install_id, "revision": candidate.revision}
            for name, candidate in skills.resolve_for_user(user_id).chosen.items()
        },
        installations={},
    )
    selection.reload_installations()
    prepared = [
        ready
        for row in _candidate_rows(selection, profile)
        if (ready := _ensure_prepared(row, selection, result.unavailable_skill_ids)) is not None
    ]
    active = {item for item in (activated_ids or []) if item}
    invoked_skills, invoked_mcp = set(invoked_skill_ids or ()), set(invoked_mcp_ids or ())
    eligible: List[plugin_runtime_models.DeferredPlugin] = []
    for inspected in filter(None, _inspect_all(prepared, selection)):
        plugin = inspected.plugin
        if plugin.unavailable_mcp_ids:
            # An installed instruction is not a working plugin. Never advertise
            # a skill-only activation when its required tool binding is absent,
            # nor substitute another account's similarly named connector.
            result.unavailable_skill_ids.update(plugin.skill_ids)
            logger.info(
                "[plugin-loader] plugin %s unavailable: missing MCP %s",
                plugin.install_id,
                ", ".join(sorted(plugin.unavailable_mcp_ids)),
            )
            continue
        _add_unambiguous(plugin, eligible)
        if (
            inspected.aliases.intersection(active)
            or invoked_skills.intersection(plugin.skill_ids)
            or invoked_mcp.intersection(plugin.mcp_ids)
        ):
            result.activated_slugs.append(plugin.slug)
        else:
            result.deferred.append(plugin)
    # A shared skill may still belong to another complete, authorized plugin.
    result.unavailable_skill_ids.difference_update(sid for item in eligible for sid in item.skill_ids)
    unavailable_invoked = result.unavailable_skill_ids.intersection(invoked_skills)
    if unavailable_invoked:
        raise PackageMissing(
            "selected skill belongs to a plugin with unavailable MCP servers",
            runtime_name=", ".join(sorted(unavailable_invoked)),
        )
    return plugin_resolution.finalize_resolution(result, eligible)
