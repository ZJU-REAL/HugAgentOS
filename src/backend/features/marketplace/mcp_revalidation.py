from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from core.capabilities.mcp.management import (
    McpHostResolutionError,
    probe_mcp_connectivity,
    tool_snapshot_hash,
    validate_remote_mcp_url,
)
from core.db.models import AdminMcpServer
from core.db.threads import run_in_session
from core.infra.exceptions import BadRequestError
from core.infra.time import utc_now
from features.marketplace import mcp_administration, mcp_listing, mcp_validation, mcp_versions
from features.marketplace.models import McpMarketItem
from sqlalchemy.orm import Session


def _listing(db: Session, slug: str):
    item = mcp_versions.require_active_item(db, slug)
    return item, mcp_versions.version_for_item(db, item)


def _settle(db: Session, item, version, status: str, reason: Optional[str]) -> Dict[str, Any]:
    item.status, item.status_reason = status, reason
    item.last_verified_at = item.updated_at = utc_now()
    db.commit()
    return mcp_listing.item_dict(db, item, version, installed=False)


def _plan(db: Session, slug: str) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    from features.marketplace import managed_items

    if managed_items.managed_by(version):
        return {"kind": "done", "result": {"slug": slug, "status": item.status, "managed": True}}
    if str((version.listing_notice or {}).get("discovery_mode") or "") == "per_install":
        if not any(str(f.get("target") or "") == "url" for f in version.auth_schema or []):
            return {"kind": "endpoint", "url": version.url}
        return {"kind": "done", "result": _settle(db, item, version, "active", "个人端点将在安装时使用用户凭据验证")}
    source = db.query(AdminMcpServer).filter(AdminMcpServer.server_id == version.source_server_id).first() if version.source_server_id else None
    if source:
        src_url, src_schema = mcp_validation.credential_free_connection(source)
        if source.transport != version.transport or src_url.strip() != version.url.strip():
            return {"kind": "done", "result": _settle(db, item, version, "changed", "原始 MCP 的连接地址或传输方式已变化，需发布新版本")}
        policy = mcp_validation.normalize_auth_config(version.auth_config, list(version.auth_schema or []))
        if policy["credential_mode"] == "auto" and src_schema != list(version.auth_schema or []):
            return {"kind": "done", "result": _settle(db, item, version, "changed", "原始 MCP 的认证参数已变化，需发布新版本")}
        db.expunge(source)
    return {
        "kind": "probe", "url": version.url,
        "allow_private_network": item.source == "admin" or mcp_validation.self_service_private_network_allowed(),
        "target": source or mcp_versions.version_probe_candidate(item, version), "from_source": source is not None,
    }


def _record_endpoint(db: Session, slug: str, error: Optional[str]) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    return _settle(db, item, version, "active", None) if error is None else _settle(db, item, version, "suspended", f"官方端点安全复检失败：{error}")


def _record_unresolved(db: Session, slug: str, error: str) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    return {**mcp_listing.item_dict(db, item, version, installed=False), "revalidation_error": error}


def _record_unsafe(db: Session, slug: str, error: str) -> Dict[str, Any]:
    mcp_administration.set_suspended(db, slug, suspended=True, reason=f"远程地址安全复检失败：{error}")
    item, version = _listing(db, slug)
    return mcp_listing.item_dict(db, item, version, installed=False)


def _record_probe(
    db: Session, slug: str, ok: bool, error: str, discovered_tools, from_source: bool, accept_changes: bool,
) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    if not ok:
        prefix = "复检连接失败" if from_source else "原始 MCP 连接已不存在，版本端点复检失败"
        return _settle(db, item, version, "changed", f"{prefix}：{error}")
    if not discovered_tools:
        return _settle(db, item, version, "changed", "复检连接成功，但远程 MCP 未返回任何工具，暂不接受新快照")
    if tool_snapshot_hash(discovered_tools) == version.tool_hash:
        return _settle(db, item, version, "active", None)
    if accept_changes and item.source == "admin":
        prev = version.version
        accepted = mcp_versions.accept_revalidated_snapshot(db, item, version, discovered_tools)
        return {**mcp_listing.item_dict(db, item, accepted, installed=False), "snapshot_accepted": True, "previous_version": prev}
    return _settle(db, item, version, "changed", "远程工具或参数结构已变化，需发布新版本并重新审核")


def _unless_suspended(db: Session, step: Callable[..., Dict[str, Any]], slug: str, *args: Any) -> Dict[str, Any]:
    """Run ``step`` unless an administrator suspended the item, which only they may lift.

    The row lock orders a suspension committed right now before or after this step.
    """
    item = db.query(McpMarketItem).filter(McpMarketItem.slug == slug).with_for_update().first()
    if item is not None and item.status == "suspended":
        return {"kind": "done", "result": {"slug": slug, "status": item.status}}
    return step(db, slug, *args)


async def revalidate_market_item(
    slug: str, *, accept_changes: bool = False, keep_suspended: bool = False,
) -> Dict[str, Any]:
    """Check a listing against its remote server and record the outcome.

    The periodic monitor passes ``keep_suspended``: its probes take up to a minute, and
    a success must not re-list an item suspended meanwhile.
    """
    async def run(step: Callable[..., Dict[str, Any]], *args: Any) -> Dict[str, Any]:
        if keep_suspended:
            return await run_in_session(_unless_suspended, step, slug, *args)
        return await run_in_session(step, slug, *args)

    plan = await run(_plan)
    if plan["kind"] == "done":
        return plan["result"]
    if plan["kind"] == "endpoint":
        try:
            await validate_remote_mcp_url(plan["url"], require_https=False)
            error = None
        except McpHostResolutionError as exc:
            return await run(_record_unresolved, str(exc))
        except BadRequestError as exc:
            error = str(exc)
        return await run(_record_endpoint, error)
    try:
        await validate_remote_mcp_url(plan["url"], allow_private_network=plan["allow_private_network"], require_https=False)
    except McpHostResolutionError as exc:
        return await run(_record_unresolved, str(exc))
    except BadRequestError as exc:
        return await run(_record_unsafe, str(exc))
    target = plan["target"]
    ok, error = await probe_mcp_connectivity(target, validate=plan["from_source"])
    return await run(_record_probe, ok, error, list(target.tools_json or []), plan["from_source"], accept_changes)
