"""Periodic remote MCP marketplace drift monitor."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from core.foundation.config.settings import settings
from core.foundation.db.threads import run_in_session
from features.marketplace.models import McpMarketItem, McpMarketVersion
from features.marketplace.mcp_revalidation import revalidate_market_item, suspended_by_check
from sqlalchemy import or_

logger = logging.getLogger(__name__)
_task: asyncio.Task | None = None


def _monitored_slugs(db) -> list[str]:
    from features.marketplace import managed_items

    rows = (
        db.query(McpMarketItem.slug, McpMarketVersion.listing_notice)
        .outerjoin(McpMarketVersion, McpMarketVersion.version_id == McpMarketItem.latest_version_id)
        .filter(
            McpMarketItem.deleted_at.is_(None),
            or_(McpMarketItem.status.in_(["active", "changed"]), suspended_by_check()),
        )
        .all()
    )
    # Owned items (e.g. data sources) are not remote endpoints to drift-check.
    return [str(slug) for slug, notice in rows if not managed_items.managed_by_notice(notice)]


async def _check(slug: str, unsafe_in_a_row: dict[str, int]) -> None:
    earlier = unsafe_in_a_row.get(slug, 0)
    result = await revalidate_market_item(slug, keep_suspended=True, earlier_failures=earlier)
    if result.get("unsafe_address"):
        unsafe_in_a_row[slug] = earlier + 1
    elif not result.get("revalidation_error"):  # an unresolved name neither passes nor fails
        unsafe_in_a_row.pop(slug, None)


async def _run() -> None:
    interval = float(settings.server.mcp_market_revalidate_interval)
    await asyncio.sleep(min(60.0, interval))
    unsafe_in_a_row: dict[str, int] = {}
    while True:
        try:
            for slug in await run_in_session(_monitored_slugs):
                try:
                    await _check(slug, unsafe_in_a_row)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "mcp_market_revalidate_failed", extra={"slug": slug, "error": str(exc)}
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("mcp_market_monitor_cycle_failed", extra={"error": str(exc)})
        await asyncio.sleep(interval)


def start_monitor() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_run(), name="mcp-marketplace-monitor")


async def stop_monitor() -> None:
    global _task
    if _task is None:
        return
    _task.cancel()
    with suppress(asyncio.CancelledError):
        await _task
    _task = None
