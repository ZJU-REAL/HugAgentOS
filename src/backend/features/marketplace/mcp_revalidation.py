from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from core.capabilities.mcp.tool_metadata import tool_snapshot_hash
from core.capabilities.mcp.cache_refresh import refresh_mcp_caches
from core.capabilities.mcp.probe import probe_mcp_connectivity
from core.capabilities.mcp.network import McpHostResolutionError, validate_remote_mcp_url
from core.foundation.db.models import AdminMcpServer
from core.foundation.db.threads import run_in_session
from core.foundation.infra.exceptions import BadRequestError
from core.foundation.infra.time import utc_now
from features.marketplace import mcp_administration, mcp_listing, mcp_validation, mcp_versions
from features.marketplace.models import McpMarketItem
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified


# How a suspension made by the check itself begins. The monitor lifts these once the address passes
# again; any other reason is an administrator's, and only an administrator lifts it.
_UNSAFE_ENDPOINT = "官方端点安全复检失败："
_UNSAFE_ADDRESS = "远程地址安全复检失败："
# Failed checks in a row before the monitor suspends an item: one wrong DNS answer on this machine
# must not take every official connector out of the market.
_UNSAFE_ROUNDS = 3


def suspended_by_check():
    """SQL condition: the check suspended the item, not an administrator."""
    return and_(
        McpMarketItem.status == "suspended",
        or_(McpMarketItem.status_reason.startswith(_UNSAFE_ENDPOINT, autoescape=True),
            McpMarketItem.status_reason.startswith(_UNSAFE_ADDRESS, autoescape=True)),
    )


def _suspended_by_check(item: McpMarketItem) -> bool:
    return item.status == "suspended" and (item.status_reason or "").startswith((_UNSAFE_ENDPOINT, _UNSAFE_ADDRESS))


def _listing(db: Session, slug: str):
    item = mcp_versions.require_active_item(db, slug)
    return item, mcp_versions.version_for_item(db, item)


def _settle(db: Session, item, version, status: str, reason: Optional[str]) -> Dict[str, Any]:
    lifted = item.status == "suspended" and status != "suspended"
    if (item.status, item.status_reason) != (status, reason):
        item.updated_at = utc_now()
    else:
        flag_modified(item, "updated_at")  # a check that found nothing new is no update; lists sort by it
    item.status, item.status_reason = status, reason
    item.last_verified_at = utc_now()
    if lifted:
        mcp_administration.restore_installations(db, item.slug, unrecorded_off=True)
    db.commit()
    if lifted:
        refresh_mcp_caches()
    return mcp_listing.item_dict(db, item, version, installed=False)


def _plan(db: Session, slug: str) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    from features.marketplace import managed_items

    if managed_items.managed_by(version):
        return {"kind": "done", "result": {"slug": slug, "status": item.status, "managed": True}}
    # Drift found here says nothing about the address; it must not lift a suspension over the address.
    keep = {"kind": "done", "result": {"slug": slug, "status": item.status}} if _suspended_by_check(item) else None
    if str((version.listing_notice or {}).get("discovery_mode") or "") == "per_install":
        if not any(str(f.get("target") or "") == "url" for f in version.auth_schema or []):
            return {"kind": "endpoint", "url": version.url}
        return {"kind": "done", "result": _settle(db, item, version, "active", "个人端点将在安装时使用用户凭据验证")}
    source = db.query(AdminMcpServer).filter(AdminMcpServer.server_id == version.source_server_id).first() if version.source_server_id else None
    if source:
        src_url, src_schema = mcp_validation.credential_free_connection(source)
        if source.transport != version.transport or src_url.strip() != version.url.strip():
            return keep or {"kind": "done", "result": _settle(db, item, version, "changed", "原始 MCP 的连接地址或传输方式已变化，需发布新版本")}
        policy = mcp_validation.normalize_auth_config(version.auth_config, list(version.auth_schema or []))
        if policy["credential_mode"] == "auto" and src_schema != list(version.auth_schema or []):
            return keep or {"kind": "done", "result": _settle(db, item, version, "changed", "原始 MCP 的认证参数已变化，需发布新版本")}
        db.expunge(source)
    return {
        "kind": "probe", "url": version.url,
        "allow_private_network": item.source == "admin" or mcp_validation.self_service_private_network_allowed(),
        "target": source or mcp_versions.version_probe_candidate(item, version), "from_source": source is not None,
    }


def _record_endpoint(db: Session, slug: str, error: Optional[str]) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    return _settle(db, item, version, "active", None) if error is None else _settle(db, item, version, "suspended", f"{_UNSAFE_ENDPOINT}{error}")


def _record_unresolved(db: Session, slug: str, error: str) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    return {**mcp_listing.item_dict(db, item, version, installed=False), "revalidation_error": error}


def _record_unsafe(db: Session, slug: str, error: str) -> Dict[str, Any]:
    item, version = _listing(db, slug)
    reason = f"{_UNSAFE_ADDRESS}{error}"
    if _suspended_by_check(item):
        return _settle(db, item, version, "suspended", reason)
    mcp_administration.set_suspended(db, slug, suspended=True, reason=reason)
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


def _record_suspected(db: Session, slug: str, error: str) -> Dict[str, Any]:
    return {**_record_unresolved(db, slug, error), "unsafe_address": True}


def _unless_suspended(db: Session, step: Callable[..., Dict[str, Any]], slug: str, *args: Any) -> Dict[str, Any]:
    """Run ``step`` unless an administrator suspended the item, which only they may lift.

    The row lock orders a suspension committed right now before or after this step.
    """
    item = db.query(McpMarketItem).filter(McpMarketItem.slug == slug).with_for_update().first()
    if item is not None and item.status == "suspended" and not _suspended_by_check(item):
        return {"kind": "done", "result": {"slug": slug, "status": item.status}}
    return step(db, slug, *args)


async def revalidate_market_item(
    slug: str, *, accept_changes: bool = False, keep_suspended: bool = False, earlier_failures: Optional[int] = None,
) -> Dict[str, Any]:
    """Check a listing against its remote server and record the outcome.

    The periodic monitor passes ``keep_suspended``: its probes take up to a minute, and
    a success must not re-list an item suspended meanwhile. It also passes how many of its
    last checks in a row found the address unsafe: only repeated failures suspend.
    """
    suspects = earlier_failures is not None and earlier_failures + 1 < _UNSAFE_ROUNDS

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
        if error is not None and suspects:
            return await run(_record_suspected, error)
        return await run(_record_endpoint, error)
    try:
        await validate_remote_mcp_url(plan["url"], allow_private_network=plan["allow_private_network"], require_https=False)
    except McpHostResolutionError as exc:
        return await run(_record_unresolved, str(exc))
    except BadRequestError as exc:
        return await run(_record_suspected if suspects else _record_unsafe, str(exc))
    target = plan["target"]
    ok, error = await probe_mcp_connectivity(target, validate=plan["from_source"])
    return await run(_record_probe, ok, error, list(target.tools_json or []), plan["from_source"], accept_changes)
