"""Decide which plugins a run defers, and render the directory that names them to the model."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from core.capabilities.mcp.configured_servers import McpServerConfigService
from core.capabilities.plugins.progressive_loading.activation_history import (
    load_activated_plugin_slugs,
    record_plugin_activation,
)
from core.capabilities.plugins.progressive_loading.models import (
    DeferredPlugin,
    ProgressiveResolution,
    load_visible_installations,
)
from core.capabilities.skills.loading import loader_factory
from core.foundation.db import engine
from core.foundation.db.models import AdminMcpServer, InstalledPlugin, McpUserGrant
from core.foundation.harness.registry.device_catalog import local_plugin_configs
from core.foundation.infra.failures import record_best_effort_failure
from sqlalchemy import and_, or_, select

logger = logging.getLogger(__name__)


def _http_transport(cfg: Any) -> bool:
    return isinstance(cfg, dict) and (
        bool(cfg.get("url")) or cfg.get("transport") in ("streamable_http", "sse")
    )


def _server_configs(
    user_id: Optional[str] = None, needed: Optional[Iterable[str]] = None
) -> Dict[str, Any]:
    """Transport lookup: global servers, plus the user's private ones when given.

    Only the transport is consulted, so the user's servers are read as their
    transport columns: no credential is decrypted and no OAuth client is built.
    They are not read at all when the shared configs hold every ``needed`` server:
    a server has one row, so the user's view of it has the same transport.
    """
    try:
        cfgs = dict(McpServerConfigService.get_instance().get_all_servers(enabled_only=True))
        if user_id:
            # Each overlay fails on its own: an unreadable database still leaves
            # the user's local plugin servers classified, as before.
            overlays = [lambda: local_plugin_configs(str(user_id), enabled_only=False)]
            if needed is None or not cfgs.keys() >= set(needed):
                overlays.insert(0, lambda: _user_server_transports(str(user_id)))
            for overlay in overlays:
                try:
                    cfgs.update(overlay())
                except Exception as fallback_error:  # noqa: BLE001
                    record_best_effort_failure(
                        "core.capabilities.plugins.progressive_loading.resolution:_server_configs",
                        fallback_error,
                    )
        return cfgs
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] server config lookup failed: %s", exc)
        return {}


def _user_server_transports(user_id: str) -> Dict[str, Dict[str, Any]]:
    """Transport of each database server the user's configuration adds over the global ones.

    The database part of ``McpServerConfigService.get_owned_servers(enabled_only=False)``:
    the user's own servers (any state) and the enabled global connectors they signed
    in to. Only the transport is emitted: a stale ``url`` left on a stdio row must
    not make it look remote.
    """
    granted = select(McpUserGrant.server_id).where(McpUserGrant.user_id == user_id)
    with engine.SessionLocal() as db:
        rows = (
            db.query(AdminMcpServer.server_id, AdminMcpServer.transport)
            .filter(
                or_(
                    AdminMcpServer.owner_user_id == user_id,
                    and_(
                        AdminMcpServer.owner_user_id.is_(None),
                        AdminMcpServer.is_enabled.is_(True),
                        AdminMcpServer.server_id.in_(granted),
                    ),
                )
            )
            .all()
        )
    return {server_id: {"transport": transport} for server_id, transport in rows}


def _skill_metadata() -> Dict[str, Any]:
    try:
        return loader_factory.get_skill_loader().load_all_metadata() or {}
    except Exception:  # noqa: BLE001
        return {}


def _build_deferred_plugin(
    row: Any,
    skills: List[str],
    mcps: List[str],
    server_cfgs: Dict[str, Any],
    skill_meta: Dict[str, Any],
) -> Optional[DeferredPlugin]:
    if (not skills and not mcps) or any(not _http_transport(server_cfgs.get(m)) for m in mcps):
        return None
    declared = [
        server_id
        for sid in skills
        for server_id in getattr(skill_meta.get(sid), "mcp_server_ids", None) or []
        if server_id and server_id not in mcps
    ]
    return DeferredPlugin(
        install_id=str(row.install_id),
        slug=str(row.slug),
        name=str(row.name or row.slug),
        description=str(row.description or ""),
        skill_ids=skills,
        mcp_ids=mcps,
        bound_mcp_ids=list(dict.fromkeys(declared)),
    )


def finalize_resolution(
    res: ProgressiveResolution,
    eligible: Sequence[DeferredPlugin],
) -> ProgressiveResolution:
    res.directory = sorted(eligible, key=lambda p: p.slug)
    deferred_ids = {p.install_id for p in res.deferred}
    eager = [p for p in eligible if p.install_id not in deferred_ids]
    res.deferred_skill_ids = {s for p in res.deferred for s in p.skill_ids} - {
        s for p in eager for s in p.skill_ids
    }
    res.deferred_mcp_ids = {m for p in res.deferred for m in p.mcp_ids} - {
        m for p in eager for m in p.mcp_ids
    }
    return res


def resolve_progressive_plugins(
    *,
    user_id: str,
    chat_id: Optional[str],
    enabled_skill_ids: Sequence[str],
    enabled_mcp_ids: Sequence[str],
    invoked_skill_ids: Optional[Sequence[str]] = None,
    invoked_mcp_ids: Optional[Sequence[str]] = None,
    load_extra_data: Optional[Callable[[], Dict[str, Any]]] = None,
    load_installations: Optional[Callable[[], List[Any]]] = None,
) -> ProgressiveResolution:
    """Decide which installed plugins this run defers.

    Runs in a worker thread (sync DB access). A plugin is deferral-eligible
    when it is visible to the user, has at least one component in this run's
    enabled sets, and none of its in-play MCP servers use stdio transport.
    Eligible plugins already activated for this chat — or explicitly invoked
    this turn — stay eager; explicit invocation is persisted as activation so
    the plugin stays loaded on subsequent turns.

    ``load_extra_data`` and ``load_installations`` hand in the turn's own reads
    of the chat row and of the user's visible installations, shared with the
    sticky resolver; without them they are read here.
    """

    enabled_skills = {s for s in enabled_skill_ids if isinstance(s, str) and s.strip()}
    enabled_mcps = {m for m in enabled_mcp_ids if isinstance(m, str) and m.strip()}
    invoked = {x for x in (invoked_skill_ids or []) if isinstance(x, str) and x.strip()}
    invoked |= {x for x in (invoked_mcp_ids or []) if isinstance(x, str) and x.strip()}

    res = ProgressiveResolution()
    try:
        rows = load_installations() if load_installations else load_visible_installations(user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] installed plugin load failed: %s", exc)
        return res

    in_play = []
    for r in rows:
        cids = r.component_ids or {}
        skills = [s for s in (cids.get("skills") or []) if s in enabled_skills]
        mcps = [m for m in (cids.get("mcp") or []) if m in enabled_mcps]
        if skills or mcps:
            in_play.append((r, skills, mcps))
    if not in_play:
        return res

    server_cfgs = _server_configs(user_id, {m for _, _, mcps in in_play for m in mcps})
    skill_meta = _skill_metadata()
    activated = set(load_activated_plugin_slugs(chat_id, load_extra_data))
    eligible: List[DeferredPlugin] = []
    newly_pinned: List[str] = []
    for r, skills, mcps in in_play:
        plugin = _build_deferred_plugin(r, skills, mcps, server_cfgs, skill_meta)
        if plugin is None:
            continue
        eligible.append(plugin)
        active = plugin.install_id in activated or plugin.slug in activated
        if not active and not invoked.isdisjoint([*skills, *mcps]):
            newly_pinned.append(plugin.install_id)
            active = True
        if not active:
            res.deferred.append(plugin)
        elif plugin.slug not in res.activated_slugs:
            res.activated_slugs.append(plugin.slug)

    if newly_pinned:
        record_plugin_activation(chat_id, newly_pinned)
    return finalize_resolution(res, eligible)


def resolve_bound_progressive_plugins(
    install_ids: Sequence[str],
    *,
    skill_filter: Optional[Any] = None,
) -> ProgressiveResolution:
    """Defer every plugin bound to a sub-agent; its activations last for this run only."""
    res = ProgressiveResolution()
    ids = [i for i in install_ids if isinstance(i, str) and i.strip()]
    if not ids:
        return res
    server_cfgs, skill_meta = _server_configs(), _skill_metadata()
    try:
        with engine.SessionLocal() as db:
            rows = db.query(InstalledPlugin).filter(InstalledPlugin.install_id.in_(ids)).all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugin-loader] bound plugin load failed: %s", exc)
        return res

    eligible: List[DeferredPlugin] = []
    for r in rows:
        cids = r.component_ids or {}
        skills = [s for s in (cids.get("skills") or []) if isinstance(s, str) and s.strip()]
        if skill_filter is not None:
            try:
                skills = list(skill_filter(skills))
            except Exception as fallback_error:  # noqa: BLE001
                record_best_effort_failure(
                    "core.capabilities.plugins.progressive_loading.resolution:resolve_bound_progressive_plugins",
                    fallback_error,
                )
        mcps = [m for m in (cids.get("mcp") or []) if isinstance(m, str) and m.strip()]
        plugin = _build_deferred_plugin(r, skills, mcps, server_cfgs, skill_meta)
        if plugin is not None:
            eligible.append(plugin)
            res.deferred.append(plugin)
    return finalize_resolution(res, eligible)


def build_plugin_directory_section(directory: Sequence[DeferredPlugin]) -> str:
    if not directory:
        return ""
    lines = [
        "## 插件目录（Progressive Plugins）",
        "以下插件为按需加载：**未加载时其技能与工具不在当前列表中**。"
        "当用户请求匹配某插件的描述、且所需能力不在当前工具/技能列表里时，先调用 "
        "`load_plugin` 工具（参数为插件标识）加载它，加载后的下一步即可使用其"
        "工具与技能。已加载过的插件无需重复调用。",
        "",
        "可用插件（`插件标识`：适用场景）：",
    ]
    for p in directory:
        desc = " ".join((p.description or "").split()) or p.name
        label = f"`{p.slug}`" if p.name == p.slug else f"`{p.slug}`（{p.name}）"
        lines.append(f"- {label}：{desc}")
    return "\n".join(lines)
