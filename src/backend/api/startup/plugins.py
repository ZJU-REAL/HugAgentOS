"""Application lifecycle operations."""
import os
from core.foundation.config.settings import settings
from core.foundation.infra.logging import get_logger
logger = get_logger(__name__)

from core.foundation.db.threads import run_db, run_in_session

def _seed_mcp_servers():
    """Seed the built-in global MCP catalog if the DB has none (idempotent).

    On compose these rows come from alembic seed migrations; the no-Docker local profile builds the
    DB with ``create_all()``, so the catalog would be empty. Only fires when no global built-in row
    exists, so it never touches alembic-seeded DBs or resurrects admin-deleted rows.
    """
    try:
        from core.foundation.db.engine import SessionLocal
        from core.capabilities.mcp.connection import encrypt_legacy_mcp_headers
        from features.marketplace.mcp_copies import reconcile_market_copies
        from features.marketplace.mcp_curated import ensure_curated_market_items
        from core.capabilities.mcp.builtin_servers import prune_removed_builtin_mcp_servers, seed_builtin_mcp_servers_if_empty

        with SessionLocal() as db:
            if pruned := prune_removed_builtin_mcp_servers(db):
                logger.info("[startup] unavailable built-in MCP rows pruned: %s", ", ".join(pruned))
            if seeded := seed_builtin_mcp_servers_if_empty(db):
                logger.info("[startup] built-in MCP catalog seeded: %s", ", ".join(seeded))
            if encrypted := encrypt_legacy_mcp_headers(db):
                logger.info("[startup] encrypted legacy MCP header rows: %d", encrypted)
            if curated := ensure_curated_market_items(db):
                logger.info("[startup] curated MCP marketplace seeded: %s", ", ".join(curated))
            if overlap := reconcile_market_copies(db):
                logger.info("[startup] marketplace MCPs with system and private copies: %s", ", ".join(overlap))
    except Exception as exc:
        logger.warning("[startup] MCP catalog seed failed: %s", exc)


async def _startup_seed_mcp_servers():
    await run_db(_seed_mcp_servers)

async def _startup_mcp_market_monitor():
    """Start periodic remote-tool drift detection after MCP rows are available."""
    try:
        from features.marketplace.mcp_monitor import start_monitor

        start_monitor()
    except Exception as exc:
        logger.warning("[startup] MCP marketplace monitor failed to start: %s", exc)

async def _shutdown_mcp_market_monitor():
    try:
        from features.marketplace.mcp_monitor import stop_monitor

        await stop_monitor()
    except Exception as exc:
        logger.warning("[shutdown] MCP marketplace monitor failed: %s", exc)

async def _startup_upgrade_sites_plugin():
    """Refresh installed builtin site instructions in both cloud and local editions."""
    from features.sites.builtin_upgrade import upgrade_builtin_sites

    if count := await run_in_session(upgrade_builtin_sites):
        logger.info("[startup] upgraded %d builtin sites installation(s)", count)

async def _startup_migrate_local_capabilities():
    """Finish capability identity migration before requests freeze allowlists."""
    from core.foundation.config.local_mode import local_mode_enabled
    if not local_mode_enabled():
        return
    from core.foundation.harness.registry.host_runtime import migrate_local_plugins, migrate_local_skills
    await run_db(migrate_local_plugins)
    await run_db(migrate_local_skills)


async def _startup_plugin_device_assets():
    """给这台机器上已有的插件补齐 / 刷新它们的本机资产。

    资产随安装包发布：插件本身没变时既不会重新安装、也不会重新同步，升级带来的修复
    就落不到位。这一步只覆盖"能力已经在这台机器上"的插件，不会凭空铺没人用的东西。
    """
    from core.foundation.config.local_mode import local_mode_enabled

    if not local_mode_enabled():
        return

    from features.desktop.local.plugins.assets import provision_present_plugins

    if ready := await run_in_session(provision_present_plugins):
        logger.info("[startup] 本机资产已就绪：%s", ", ".join(ready))

async def _startup_backfill_tool_schemas():
    """Capture real tool schemas for servers a plugin manifest only named."""
    from core.capabilities.mcp.tool_schema_backfill import backfill_missing_tool_schemas

    count = await backfill_missing_tool_schemas()
    if count:
        logger.info("[startup] tool schemas captured for %d MCP server(s)", count)

async def _startup_backfill_api_protocol():
    """Record each pre-existing endpoint's wire protocol, then its thinking facts."""
    from core.models.probing.backfill import (
        backfill_missing_api_protocol,
        backfill_missing_reasoning_field,
        backfill_missing_thinking_off,
    )

    # Order matters: the last two need the protocol recorded first (only chat-completions endpoints
    # are probed for the reasoning field, and the off control is observed on the endpoint's own wire).
    for fact, backfill in (
        ("api_protocol", backfill_missing_api_protocol),
        ("reasoning_field", backfill_missing_reasoning_field),
        ("thinking_off", backfill_missing_thinking_off),
    ):
        if count := await backfill():
            logger.info("[startup] %s recorded for %d model provider(s)", fact, count)

async def _startup_backfill_embedding_facts():
    """Record native width and ``dimensions`` support for pre-existing embedding models."""
    from core.models.retrieval.embedding_facts import backfill_missing_embedding_facts

    count = await backfill_missing_embedding_facts()
    if count:
        logger.info("[startup] embedding facts recorded for %d model provider(s)", count)

def _seed_default_plugins():
    """Install edition-specific default plugins once per persistent database.

    Local/desktop installs run the equivalent bootstrap in ``cli.py`` before the API is imported.
    Compose needs a database-backed marker, so that a default a user uninstalled is not
    resurrected by a container restart. Enterprise bundles go through the startup seam, so CE
    never imports their implementations.
    """
    edition = settings.edition.edition
    if edition not in {"ce", "ee"}:
        return
    if settings.deploy.is_local:
        from features.desktop.capabilities import device_catalog

        # Hybrid capabilities come from the authenticated cloud account. Local
        # defaults also respect the installer's explicit onboarding opt-in.
        if os.getenv("HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS") != "1" or device_catalog.active():
            return

    from core.foundation.db.engine import SessionLocal
    from orchestration.workers.edition_startup import bootstrap_edition_plugins
    from core.capabilities.plugins.management import ensure_default_plugins_bootstrapped
    from core.capabilities.constants import DEFAULT_BOOTSTRAP_PLUGIN_SLUGS
    from features.workbench.ui.contributions import refresh_builtin_ui_contributions
    from core.capabilities.plugins.management.defaults import backfill_builtin_plugin_presentation, ensure_visualize_plugin_bootstrapped

    db = SessionLocal()
    try:
        if edition == "ce" and not settings.deploy.is_local and ensure_default_plugins_bootstrapped(db):
            logger.info(
                "[startup] default plugins bootstrapped: %s",
                ", ".join(DEFAULT_BOOTSTRAP_PLUGIN_SLUGS),
            )
        ensure_visualize_plugin_bootstrapped(db)
        edition_plugins = bootstrap_edition_plugins(db) if edition == "ee" else ()
        if edition_plugins:
            logger.info(
                "[startup] edition plugins bootstrapped: %s",
                ", ".join(edition_plugins),
            )
        # UI 贡献声明与安装记录同表存储，但它是展示配置、不携带用户状态：
        # 每次启动与 bundle 清单对齐，存量安装（列为 NULL）和改过 ui 声明
        # 未抬版本的 bundle 才能在重启后拿到最新界面贡献。
        refresh_builtin_ui_contributions(db)
        backfill_builtin_plugin_presentation(db)
    except Exception as exc:
        logger.error("[startup] default plugin bootstrap failed: %s", exc)
        # These plugins preserve advertised edition capabilities. Do not report
        # a healthy deployment with only a partial/default-missing toolset.
        raise
    finally:
        db.close()


async def _startup_seed_default_plugins():
    await run_db(_seed_default_plugins)
