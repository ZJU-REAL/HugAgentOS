"""Application lifecycle background workers and startup preloaders."""
import asyncio
import contextlib
import os
import time
from typing import Callable

from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)

_automation_scheduler = None
_kb_wiki_worker = None
_kb_index_worker = None
_distillation_scheduler = None
_idle_reaper_task = None


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "y", "on"}


async def _start_registered_worker(env_name: str, label: str, state_key: str, factory: Callable[[], object]):
    if env_name and not _env_flag(env_name, True):
        logger.info("[startup] %s disabled", label)
        return None
    try:
        worker = factory()
        if worker is None:
            return None
        await worker.start()
        from core.foundation.infra.concurrency import background

        background.register_worker(state_key, worker)
        return worker
    except Exception as exc:
        logger.warning("[startup] %s failed to start: %s", label, exc)
        return None


async def _stop_worker(worker, label: str) -> None:
    if worker is None:
        return
    try:
        await worker.stop()
    except Exception as exc:
        logger.warning("[shutdown] %s stop failed: %s", label, exc)


async def _shutdown_automation_scheduler():
    if _automation_scheduler is not None:
        await _automation_scheduler.stop()


async def _shutdown_idle_session_reaper():
    global _idle_reaper_task
    if _idle_reaper_task is not None:
        _idle_reaper_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _idle_reaper_task
        _idle_reaper_task = None


async def _startup_idle_session_reaper():
    try:
        from core.workspace.sandbox import get_sandbox_provider

        reap = getattr(get_sandbox_provider(), "reap_idle_sessions", None)
        if reap is None:
            return

        async def _run():
            while True:
                await asyncio.sleep(120)
                try:
                    if n := await reap():
                        logger.info("[idle-reaper] reaped %d idle sandbox session(s)", n)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    logger.warning("[idle-reaper] reap cycle failed: %s", e)

        global _idle_reaper_task
        _idle_reaper_task = asyncio.create_task(_run())
        from core.foundation.infra.concurrency import background

        background.register_worker("idle_session_reaper", _idle_reaper_task)
        logger.info("[startup] idle sandbox-session reaper started")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[startup] idle session reaper failed to start: %s", exc)


async def _startup_preload():
    """Pre-load application caches in the background at startup."""
    if not _env_flag("STARTUP_PRELOAD_ENABLED", True):
        logger.info("[startup] Preload disabled for current environment")
        return

    async def _run():
        start = time.monotonic()

        async def _run_sync(label: str, func: Callable[[], None]) -> None:
            try:
                await asyncio.to_thread(func)
                logger.info("[startup] %s loaded", label)
            except Exception as exc:
                logger.warning("[startup] %s preload failed: %s", label, exc)

        def _load_skill_metadata() -> None:
            from core.capabilities.skills.loading.loader_factory import get_skill_loader

            logger.info("[startup] Skill metadata loaded: %d skills", len(get_skill_loader().load_all_metadata()))

        def _sync_builtin_skills() -> None:
            from core.capabilities.skills.store import hooks as skill_store_hooks
            from core.capabilities.skills.store.publish import enabled as skill_store_enabled

            if skill_store_enabled():
                skill_store_hooks.start_reconciling()
                logger.info("[startup] Skill store reconcile scheduled")
            else:
                from core.capabilities.skills.local_folders import sync_builtin_skills_to_sandbox_dir

                logger.info("[startup] Built-in skills synced to sandbox dir: %d", sync_builtin_skills_to_sandbox_dir())
            try:
                from core.capabilities.skills.local_folders import get_user_skills_root

                get_user_skills_root()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[startup] pre-create user skills root failed: %s", exc)
            try:
                from integrations.yida.storage import yida_shared_workspace_dir

                p = yida_shared_workspace_dir()
                p.mkdir(parents=True, exist_ok=True)
                p.chmod(0o777)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[startup] pre-create yida shared workspace failed: %s", exc)

        def _warm_runtime_catalog() -> None:
            from core.capabilities.catalog.public_catalog import warmup_runtime_catalog_cache

            warmup_runtime_catalog_cache()
            logger.info("[startup] Runtime catalog DB overlay warmed")

        def _warm_knowledge_directory() -> None:
            from features.knowledge.edition import warm_collections

            warm_collections()

        def _backfill_nav() -> None:
            from core.foundation.db.engine import SessionLocal
            from core.workspace.site_content.branding import backfill_login_logo, backfill_navigation_entries

            with SessionLocal() as db:
                if changed := backfill_navigation_entries(db):
                    logger.info("[startup] page_config navigation backfilled (%d field(s))", changed)
                if backfill_login_logo(db):
                    logger.info("[startup] page_config branding.login_logo_url backfilled")

        from prompts.prompt_config import load_prompt_config
        from prompts.prompt_runtime import warmup_prompt_cache

        for label, fn in (
            ("Prompt config", load_prompt_config),
            ("Skill metadata", _load_skill_metadata),
            ("Built-in skills sandbox sync", _sync_builtin_skills),
            ("Runtime catalog", _warm_runtime_catalog),
            ("Prompt cache", warmup_prompt_cache),
            ("Knowledge directory", _warm_knowledge_directory),
            ("Page config nav backfill", _backfill_nav),
        ):
            await _run_sync(label, fn)
        logger.info("[startup] Preload complete in %.2fs", time.monotonic() - start)

    from core.foundation.infra.concurrency.background import spawn

    spawn(_run(), name="startup.preload")


async def _startup_automation_scheduler():
    global _automation_scheduler
    from orchestration.automations.automation_scheduler import AutomationScheduler

    _automation_scheduler = await _start_registered_worker(
        "AUTOMATION_ENABLED", "Automation scheduler", "automation_scheduler", AutomationScheduler
    )


async def _startup_kb_wiki_worker():
    global _kb_wiki_worker
    from features.knowledge.wiki.worker import WikiIngestWorker

    _kb_wiki_worker = await _start_registered_worker(
        "KB_WIKI_ENABLED", "KB wiki worker", "kb_wiki_worker", WikiIngestWorker
    )


async def _startup_kb_index_worker():
    global _kb_index_worker
    from features.knowledge.index_worker import KBIndexWorker

    _kb_index_worker = await _start_registered_worker(
        "KB_INDEX_WORKER_ENABLED", "KB index worker", "kb_index_worker", KBIndexWorker
    )


async def _shutdown_kb_index_worker():
    global _kb_index_worker
    await _stop_worker(_kb_index_worker, "KB index worker")
    _kb_index_worker = None


async def _shutdown_kb_wiki_worker():
    global _kb_wiki_worker
    await _stop_worker(_kb_wiki_worker, "KB wiki worker")
    _kb_wiki_worker = None


async def _startup_channel_manager():
    if not _env_flag("CHANNEL_BOTS_ENABLED", True):
        logger.info("[startup] Channel bots disabled")
        return
    try:
        from integrations.channels.manager import get_manager
        from core.foundation.infra.concurrency import background

        mgr = get_manager()
        await mgr.start_all()
        background.register_worker("channel_manager", mgr)
    except Exception as exc:
        logger.warning("[startup] Channel manager failed to start: %s", exc)


async def _startup_distillation_scheduler():
    global _distillation_scheduler
    from orchestration.workers.edition_startup import create_distillation_scheduler

    _distillation_scheduler = await _start_registered_worker(
        "", "Distillation cron scheduler", "distillation_scheduler", create_distillation_scheduler
    )


async def _startup_home_suggestions_scheduler():
    try:
        from orchestration.workers.home_suggestions_scheduler import HomeSuggestionsScheduler

        await HomeSuggestionsScheduler().start()
    except Exception as exc:
        logger.warning("[startup] home suggestions scheduler failed to start: %s", exc)


async def _shutdown_pools():
    """Close chat MCP sessions, workers, observations, and Redis on shutdown."""
    from core.foundation.harness.observation_writer import flush_observations
    from core.foundation.infra.redis import close_redis
    from core.agent.mcp.chat_sessions import close_chat

    await close_chat()
    for name, coro in (
        ("automation_scheduler_shutdown_error", _shutdown_automation_scheduler()),
        ("distillation_scheduler_shutdown_error", _distillation_scheduler.stop() if _distillation_scheduler is not None else None),
        ("idle_reaper_shutdown_error", _shutdown_idle_session_reaper()),
    ):
        if coro is None:
            continue
        try:
            await coro
        except Exception as e:
            logger.warning(name, error=str(e))
    await asyncio.to_thread(flush_observations, 5.0)
    try:
        await close_redis()
    except Exception as e:
        logger.warning("redis_shutdown_error", error=str(e))
