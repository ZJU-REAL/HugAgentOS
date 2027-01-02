from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from core.foundation.db.models import UserAgent
from core.foundation.infra.exceptions import ResourceNotFoundError
from features.marketplace import agent_catalog, agent_metadata, skill_installation, skill_metadata
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
_MAX_DESC = 20


def installed_slugs(db: Session, owner_user_id: Optional[str], slugs: List[str]) -> set:
    if not slugs:
        return set()
    q = db.query(UserAgent.source_market_slug).filter(UserAgent.source_market_slug.in_(slugs))
    q = q.filter(UserAgent.owner_type == "admin") if owner_user_id is None else q.filter(UserAgent.owner_type == "user", UserAgent.user_id == owner_user_id)
    return {r[0] for r in q.all()}


def annotate_installed(items: List[Dict[str, Any]], db: Session, owner_user_id: Optional[str]) -> List[Dict[str, Any]]:
    if not items:
        return items
    installed = installed_slugs(db, owner_user_id, [it["slug"] for it in items])
    for it in items:
        it["installed"] = it["slug"] in installed
    return items


def is_installed(db: Session, slug: str, owner_user_id: Optional[str]) -> bool:
    return bool(installed_slugs(db, owner_user_id, [slug]))


def resolve_market_entry(db: Session, slug: str) -> Dict[str, Any]:
    b = agent_catalog.read_bundle(slug)
    if b:
        raw_tags = b.get("ontology_tags") or b.get("tags") or []
        return {
            "name": b.get("name") or slug, "avatar": b.get("avatar") or "", "description": b.get("description") or "",
            "summary": b.get("summary") or "", "system_prompt": b.get("system_prompt") or "",
            "welcome_message": b.get("welcome_message") or "", "suggested_questions": list(b.get("suggested_questions") or []),
            "model_config": dict(b.get("model_config") or {}), "bindings": agent_metadata.bindings_of(b),
            "ontology_tags": [str(t) for t in raw_tags if str(t).startswith("ontology:")],
        }
    sub = agent_catalog.get_approved_submission(db, slug)
    if sub is None:
        raise ResourceNotFoundError("marketplace_agent", slug)
    return {
        "name": sub.name or slug, "avatar": sub.avatar or "", "description": sub.description or "",
        "summary": sub.summary or "", "system_prompt": sub.system_prompt or "",
        "welcome_message": sub.welcome_message or "", "suggested_questions": list(sub.suggested_questions or []),
        "model_config": dict(sub.model_config_snapshot or {}),
        "bindings": agent_metadata.normalize_binding_lists(sub.bindings_snapshot),
        "ontology_tags": [str(t) for t in (sub.tags or []) if str(t).startswith("ontology:")],
    }


def resolve_bindings(
    db: Session, bindings: Dict[str, List[str]], owner_user_id: Optional[str],
    operator_name: Optional[str], install_skill=None,
) -> tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    from core.capabilities.agents.edition import UserAgentService
    from core.capabilities.catalog.switches import get_enabled_ids
    from core.capabilities.plugins import management as plugin_service
    from features.marketplace.install_permission import market_install_gate

    install_skill = install_skill or skill_installation.install_marketplace_skill
    may_install = market_install_gate(db, owner_user_id)
    avail = UserAgentService(db).list_available_resources(owner_user_id=owner_user_id)
    avail_skill = {s["id"] for s in avail.get("skills", [])}
    avail_mcp = {s["id"] for s in avail.get("mcp_servers", [])} | set(get_enabled_ids("mcp"))
    avail_plugin = {p["id"] for p in avail.get("plugins", [])}
    avail_kb = {k["id"] for k in avail.get("kb_spaces", [])}

    final: Dict[str, List[str]] = {"skill_ids": [], "mcp_server_ids": [], "plugin_ids": [], "kb_ids": []}
    report: Dict[str, List[str]] = {"bound": [], "installed": [], "dropped": [], "needs_secret": []}

    for mid in _expand_portable_bindings(db, bindings.get("mcp_server_ids", []), avail_mcp, owner_user_id):
        if mid in final["mcp_server_ids"]:
            continue
        if mid in avail_mcp:
            final["mcp_server_ids"].append(mid)
            report["bound"].append(f"mcp:{mid}")
        else:
            report["dropped"].append(f"mcp:{mid}")

    for sid in bindings.get("skill_ids", []):
        if sid in avail_skill:
            final["skill_ids"].append(sid)
            report["bound"].append(f"skill:{sid}")
        elif not may_install("skill", sid):
            report["dropped"].append(f"skill:{sid}")
        else:
            try:
                res = install_skill(db, sid, owner_user_id=owner_user_id, secrets={})
                final["skill_ids"].append(res["id"])
                report["installed"].append(f"skill:{sid}")
                if skill_metadata.market_skill_requires_secrets(sid):
                    report["needs_secret"].append(f"skill:{sid}")
            except Exception as exc:  # noqa: BLE001
                logger.info("agent clone: skill binding unresolved %s (%s)", sid, exc)
                report["dropped"].append(f"skill:{sid}")

    for pslug in bindings.get("plugin_ids", []):
        gid = f"{pslug}@global"
        match = gid if gid in avail_plugin else next((p for p in avail_plugin if p.startswith(f"{pslug}@")), None)
        if match:
            final["plugin_ids"].append(match)
            report["bound"].append(f"plugin:{pslug}")
        elif not may_install("plugin", pslug):
            report["dropped"].append(f"plugin:{pslug}")
        else:
            try:
                res = plugin_service.install_plugin(db, pslug, owner_user_id=owner_user_id, secrets={}, created_by=operator_name)
                final["plugin_ids"].append(res["install_id"])
                report["installed"].append(f"plugin:{pslug}")
                if res.get("required_secrets") or res.get("requires_secret"):
                    report["needs_secret"].append(f"plugin:{pslug}")
            except Exception as exc:  # noqa: BLE001
                logger.info("agent clone: plugin binding unresolved %s (%s)", pslug, exc)
                report["dropped"].append(f"plugin:{pslug}")

    for kid in bindings.get("kb_ids", []):
        if kid in avail_kb:
            final["kb_ids"].append(kid)
            report["bound"].append(f"kb:{kid}")
        else:
            report["dropped"].append(f"kb:{kid}")
    return final, report


def install_marketplace_agent(
    db: Session, slug: str, *, owner_user_id: Optional[str], operator_name: Optional[str] = None,
    entry: Optional[Dict[str, Any]] = None, install_skill=None,
) -> Dict[str, Any]:
    from core.capabilities.agents.edition import UserAgentService

    entry = entry if entry is not None else resolve_market_entry(db, slug)
    final_bindings, report = resolve_bindings(db, entry["bindings"], owner_user_id, operator_name, install_skill=install_skill)
    mc = entry.get("model_config") or {}
    data: Dict[str, Any] = {
        "name": entry["name"], "avatar": entry.get("avatar") or None,
        "description": (entry.get("summary") or entry.get("description") or "")[:_MAX_DESC],
        "system_prompt": entry.get("system_prompt") or "", "welcome_message": entry.get("welcome_message") or "",
        "suggested_questions": list(entry.get("suggested_questions") or []),
        **final_bindings, "source_market_slug": slug, "ontology_tags": list(entry.get("ontology_tags") or []),
        **{k: mc[k] for k in ("temperature", "max_tokens", "max_iters", "timeout") if mc.get(k) is not None},
    }
    agent = UserAgentService(db).create(
        user_id=owner_user_id, operator_name=operator_name,
        owner_type="admin" if owner_user_id is None else "user", data=data,
    )
    logger.info(
        "agent_market_install: slug=%s owner=%s agent=%s bound=%d installed=%d dropped=%d",
        slug, owner_user_id or "global", agent["agent_id"],
        len(report["bound"]), len(report["installed"]), len(report["dropped"]),
    )
    return {
        "agent_id": agent["agent_id"], "slug": slug,
        "owner": "self" if owner_user_id else "global", "install_report": report, "message": "子智能体已安装",
    }


def _expand_portable_bindings(db, mcp_ids: List[str], available: set, owner_user_id: Optional[str]) -> List[str]:
    from features.marketplace import managed_items

    aliases = managed_items.portable_bindings()
    if not any(mid in aliases for mid in mcp_ids):
        return list(mcp_ids)
    from sqlalchemy import or_
    from core.capabilities.mcp.configured_servers import mcp_owner
    from core.foundation.db.models import AdminMcpServer

    owners = [AdminMcpServer.owner_user_id.is_(None)] + ([AdminMcpServer.owner_user_id == owner_user_id] if owner_user_id else [])
    rows = db.query(AdminMcpServer).filter(AdminMcpServer.is_enabled.is_(True), or_(*owners)).order_by(AdminMcpServer.sort_order, AdminMcpServer.server_id).all()
    out: List[str] = []
    for mid in mcp_ids:
        if mid not in aliases:
            out.append(mid)
            continue
        family = [r.server_id for r in rows if mcp_owner(r.extra_config) == aliases[mid] and r.server_id in available]
        out.extend(family or [mid])
    return out
