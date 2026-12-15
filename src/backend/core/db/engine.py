"""Database configuration and session management."""

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Generator

from core.config.settings import settings
from core.db.connection import utc_connect_args
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, QueuePool

logger = logging.getLogger(__name__)


def _resolve_database_url() -> str:
    """Resolve database URL with a dev-safe fallback."""
    url = settings.db.url
    if url.startswith("postgresql://"):
        try:
            import psycopg2  # type: ignore # noqa: F401
        except ModuleNotFoundError:
            fallback = settings.db.sqlite_fallback_url
            logger.warning(
                "psycopg2 is not installed, fallback to SQLite for local run. fallback=%s",
                fallback,
            )
            return fallback
    return url


@dataclass(frozen=True)
class ThreadBudget:
    """How many threads of one process can hold a database connection at once.

    Database work runs on threads, never on the event loop, and a process has two
    pools of them: anyio's default limiter (sync routes and dependencies, and
    ``core.db.threads.run_db``) and the event loop's default executor
    (``asyncio.to_thread``). The connection pool is one connection per thread of
    both, plus a little overflow for the few dedicated threads outside them
    (sub-agent runs, index workers, schedulers), which otherwise queue on
    ``DB_POOL_TIMEOUT``. A pool larger than this only reserves Postgres
    connections no thread can use; a smaller one makes threads wait for each
    other inside a request.
    """

    request_threads: int
    background_threads: int
    overflow: int = 10

    @property
    def pool_size(self) -> int:
        return self.request_threads + self.background_threads


def thread_budget() -> ThreadBudget:
    """The one place the per-process thread limits and the pool size come from."""
    return ThreadBudget(
        request_threads=settings.db.worker_threads,
        # CPython's own default for the loop executor, made explicit so the
        # pool is sized against the number the executor will really use.
        background_threads=min(32, (os.cpu_count() or 1) + 4),
    )


# Database URL from environment variable
DATABASE_URL = _resolve_database_url()

engine_kwargs = {
    "pool_pre_ping": True,
    "echo": settings.db.echo,
}

if DATABASE_URL.startswith("sqlite://"):
    # SQLite-specific options for local development/testing.
    engine_kwargs["connect_args"] = {"check_same_thread": False}
    # Streaming requests can hold connections for a long time. NullPool avoids
    # exhausting a small QueuePool in local SQLite dev mode.
    if settings.deploy.is_local and make_url(DATABASE_URL).database not in (None, "", ":memory:"):
        # Retain a few SQLite page/schema caches instead of reopening the file
        # for every capability lookup. Unlimited overflow keeps the old NullPool
        # behavior for long streams: no request waits for a free connection.
        # A fresh connection re-parses the whole schema (hundreds of tables) and
        # re-applies the WAL pragma before its first statement, which on a real
        # desktop database costs several milliseconds per request on every OS.
        engine_kwargs.update(poolclass=QueuePool, pool_size=8, max_overflow=-1, pool_use_lifo=True)
    else:
        engine_kwargs["poolclass"] = NullPool
else:
    engine_kwargs["pool_size"] = thread_budget().pool_size
    engine_kwargs["max_overflow"] = thread_budget().overflow
    engine_kwargs["pool_timeout"] = settings.db.pool_timeout
    # 等锁必须有上界：无上界的行锁等待会把持有它的工作线程（或误写成 async 的路由的
    # 事件循环）无限期占住，另一侧又要等这条请求收尾才能释放锁，形成互相干等的死结。
    # 等锁与等连接同属「等数据库资源」，共用 DB_POOL_TIMEOUT 一个阈值。
    if make_url(DATABASE_URL).get_backend_name() == "postgresql":
        engine_kwargs["connect_args"] = utc_connect_args(DATABASE_URL)
        engine_kwargs["connect_args"]["options"] += (
            f" -c lock_timeout={settings.db.pool_timeout * 1000}"
        )


def apply_sqlite_concurrency_pragmas(target, busy_timeout_seconds: int) -> None:
    """让 SQLite 能承受多线程并发访问。

    * ``journal_mode=WAL``：缺省的回滚日志模式下读写互斥——**一个还开着的读事务就
      能把写请求逼到** ``database is locked``。本机后端里能力准备在多个线程写库，
      同时启动 seeding、能力视图重建、记忆初始化还在读同一个文件，于是首次能力
      同步 123 项里有 4 项直接失败。WAL 下读不再挡写，只有写与写需要排队。
    * ``busy_timeout``：排队要等多久。pysqlite 自带 5 秒，对上面这种成批写入偏紧。
      等锁与等连接同属「等数据库资源」，沿用 ``DB_POOL_TIMEOUT`` 这一个阈值——与
      Postgres 分支拿它做 ``lock_timeout`` 是同一套口径，不新增开关。

    内存库不落盘，``journal_mode`` 对它无意义（SQLite 保持 ``memory``），设置无害，
    因此不为它分叉。
    """

    @event.listens_for(target, "connect")
    def _set_pragmas(dbapi_connection, _connection_record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={int(busy_timeout_seconds * 1000)}")
        finally:
            cursor.close()


# Create engine
engine = create_engine(DATABASE_URL, **engine_kwargs)

if DATABASE_URL.startswith("sqlite://"):
    apply_sqlite_concurrency_pragmas(engine, settings.db.pool_timeout)

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for models
Base = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """
    Dependency function to get database session.

    Usage:
        @app.get("/items")
        def get_items(db: Session = Depends(get_db)):
            return db.query(Item).all()
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _merge_duplicate_identities() -> None:
    """合并历史遗留的重复影子用户。

    桌面本机库没有 alembic，数据修复只能挂在启动上；必须跑在调和器建索引之前，因为
    ``users_shadow.user_center_id`` 的唯一索引在库里还有重复行时建不起来。装了唯一
    索引之后就直接返回，稳态下不再扫表。这一步永远不能拦住启动——合并失败就带着重复
    继续跑，索引随后也会被跳过，下次启动再试。
    """
    try:
        from core.db.identity_dedup import merge_duplicate_user_shadows

        report = merge_duplicate_user_shadows(engine)
        if report.get("groups"):
            logger.warning("Duplicate user shadows merged: %s", report)
    except Exception as error:  # noqa: BLE001 - 启动路径，任何失败都只记录
        logger.error("Duplicate user shadow merge failed, leaving rows untouched: %s", error)


# What ``init_db`` last reconciled in this process on behalf of the CLI launcher.
# ``hugagent serve`` reconciles the schema before importing the app, and the app's
# lifespan would otherwise reconcile the very same schema again a second later.
_reconciled_schema: tuple | None = None


def _schema_fingerprint() -> tuple:
    from core.harness.registry.schema_lifecycle import registration_state

    return (
        str(engine.url),
        tuple(sorted(Base.metadata.tables)),
        tuple(registration_state().callbacks),
    )


def remember_reconciled_schema() -> None:
    """Record that ``init_db`` just completed for the current models and schema hooks."""
    global _reconciled_schema
    _reconciled_schema = _schema_fingerprint()


def schema_already_reconciled() -> bool:
    """True when this process already reconciled exactly this schema (no new models or hooks)."""
    return _reconciled_schema is not None and _reconciled_schema == _schema_fingerprint()


def init_db():
    """Initialize or reconcile the database schema for the active edition."""
    from sqlalchemy import inspect

    # SQLite schemas are evolved here rather than by Alembic. When this run creates the
    # chat read-position table, seed it the way the chatread01 migration does.
    tables = set(inspect(engine).get_table_names()) if engine.dialect.name == "sqlite" else set()
    seed_read_states = "chat_sessions" in tables and "chat_read_states" not in tables
    _init_schema()
    if seed_read_states:
        from core.chat.read_state import seed_read_states as seed

        with engine.begin() as connection:
            seeded = seed(connection)
        logger.info("Chat read positions seeded for %d existing chats", seeded)


def _init_schema():
    _init_schema_tables()
    if engine.dialect.name == "sqlite":
        # SQLite skips alembic, so data copies that ship as migrations run here once.
        from core.db.data_repair import copy_market_permissions_once

        with engine.begin() as connection:
            if copy_market_permissions_once(connection):
                logger.info("Market install permissions split from self-add permissions")
        from core.db.prompt_pool_upgrade import move_prompt_pool_to_rows

        with engine.begin() as connection:
            moved = move_prompt_pool_to_rows(connection)
        if moved:
            logger.info("Prompt version pool moved to row storage: %d versions", moved)
        from core.db.skill_versions_upgrade import ensure_schema, seed_initial_skill_versions

        with engine.begin() as connection:
            ensure_schema(connection)
            seeded = seed_initial_skill_versions(connection)
        if seeded:
            logger.info("Skill version history started for %d skills", seeded)


def _init_schema_tables():
    if engine.dialect.name == "sqlite":
        from core.db.batch_retirement import retire_batch_execution
        from sqlalchemy import inspect

        with engine.begin() as connection:
            if inspect(connection).has_table("batch_plans"):
                retire_batch_execution(connection)
    if settings.deploy.is_local and engine.dialect.name == "sqlite":
        from core.db.resource_owner_upgrade import reconcile_resource_owners

        from core.db.audio_model_upgrade import reconcile_audio_model_type

        reconcile_audio_model_type(engine)
        reconcile_resource_owners(engine)
        from core.db.site_storage_retirement import retire_site_storage
        from core.harness.registry.schema_lifecycle import initialize_local_schema

        directory = settings.storage.root / "migration-backups"
        directory = Path(os.getenv("SITE_STORAGE_BACKUP_DIR", str(directory)))
        retire_site_storage(engine, directory)
        initialize_local_schema()
    if settings.edition.edition == "ce":
        from core.db.ontology_retirement import has_ontology_data, retire_ontology

        # Local SQLite has no Alembic: retire ontology data here (ce_0035 elsewhere).
        with engine.begin() as connection:
            if has_ontology_data(connection):
                logger.info("Ontology data retired: %s", retire_ontology(connection))
        if settings.deploy.is_local:
            from core.db.local_schema_upgrade import (
                reconcile_local_chat_sequences,
                reconcile_local_task_numbers,
            )

            # 本机库的数据修复都在这里，且都排在下面的 schema 调和之前。
            _merge_duplicate_identities()
            from core.db.local_personal_file_upgrade import reconcile_local_personal_filenames

            file_report = reconcile_local_personal_filenames(engine)
            if file_report['renamed']:
                logger.info('Local historical personal filenames repaired: %s', file_report)
            local_report = reconcile_local_chat_sequences(engine)
            if any(local_report.values()):
                logger.info("Local database compatibility schema reconciled: %s", local_report)
            task_report = reconcile_local_task_numbers(engine)
            if any(task_report.values()):
                logger.info("Local task numbers reconciled: %s", task_report)

        from core.db.edition import ce_reconcile_schema

        report = ce_reconcile_schema(engine)
        if any(report.values()):
            logger.info("CE database schema reconciled: %s", report)
        if settings.deploy.is_local:
            from core.db.local_personal_inbox_upgrade import reconcile_local_personal_inbox

            # Needs the router columns the reconciler just added (ce_0037's data half).
            inbox_report = reconcile_local_personal_inbox(engine)
            if any(inbox_report.values()):
                logger.info("Local personal inbox reconciled: %s", inbox_report)
            # 桌面本机单机库：再补一次全量 create_all，把共享树 metadata 里的全部表
            # 建齐。EE 风格树（如 HugAgentOS）在 CE 运行时下仍会触达团队等 EE 查询
            # 路径——空表让其自然返回空结果，而不是 sqlite "no such table" 500。
            # 完整版的 core.db.models 门面会注册 EE 模型；CE overlay 则只导出
            # 社区模型。共享引擎无需、也不得直接依赖 edition_ee 包。
            from core.db import models  # noqa: F401

            Base.metadata.create_all(bind=engine)
        return
    # Import models so SQLAlchemy metadata is populated before create_all().
    from core.db import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
