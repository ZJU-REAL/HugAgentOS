"""Database configuration and session management."""

import logging
import os
from dataclasses import dataclass
from typing import Generator

from core.foundation.config.settings import settings
from core.foundation.db.utc_datetime import utc_connect_args
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, QueuePool

logger = logging.getLogger(__name__)


def _resolve_database_url() -> str:
    """Resolve database URL with a dev-safe fallback."""
    url = settings.db.url
    if settings.deploy.is_local and make_url(url).get_backend_name() == "postgresql":
        try:
            make_url(url).get_dialect().import_dbapi()
        except ModuleNotFoundError as error:
            fallback = settings.db.sqlite_fallback_url
            logger.warning(
                "%s is not installed, using SQLite for this local run: %s", error.name, fallback
            )
            return fallback
    # A server without its driver must not start: it would collect its data in a scratch file.
    return url


@dataclass(frozen=True)
class ThreadBudget:
    """How many threads of one process can hold a database connection at once.

    Database work runs on two thread pools, never on the event loop: anyio's default
    limiter (sync routes and dependencies, ``core.foundation.db.threads.run_db``) and the loop's
    default executor (``asyncio.to_thread``). The connection pool has one connection per
    thread of both, plus a little overflow for the few dedicated threads outside them
    (sub-agent runs, index workers, schedulers). A larger pool reserves Postgres
    connections no thread can use; a smaller one makes threads wait inside a request.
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


DATABASE_URL = _resolve_database_url()

engine_kwargs = {
    "pool_pre_ping": True,
    "echo": settings.db.echo,
    # Statement values (password hashes, conversations) stay out of error messages and logs.
    "hide_parameters": True,
}

if DATABASE_URL.startswith("sqlite://"):
    engine_kwargs["connect_args"] = {"check_same_thread": False}
    if settings.deploy.is_local and make_url(DATABASE_URL).database not in (None, "", ":memory:"):
        # A fresh connection re-parses the whole schema (hundreds of tables) and re-applies
        # the WAL pragma, several milliseconds per request on a real desktop database, so a
        # few are kept. Unlimited overflow: long streams never wait for a free connection.
        engine_kwargs.update(poolclass=QueuePool, pool_size=8, max_overflow=-1, pool_use_lifo=True)
    else:
        # Long streaming requests would exhaust a small QueuePool in local SQLite dev mode.
        engine_kwargs["poolclass"] = NullPool
else:
    engine_kwargs["pool_size"] = thread_budget().pool_size
    engine_kwargs["max_overflow"] = thread_budget().overflow
    engine_kwargs["pool_timeout"] = settings.db.pool_timeout
    # 等锁必须有上界：否则等行锁的工作线程（或误写成 async 的路由的事件循环）会被无限期占住，
    # 而持锁的一侧又要等这条请求收尾，互相干等成死结。与等连接共用 DB_POOL_TIMEOUT 一个阈值。
    if make_url(DATABASE_URL).get_backend_name() == "postgresql":
        engine_kwargs["connect_args"] = utc_connect_args(DATABASE_URL)
        engine_kwargs["connect_args"][
            "options"
        ] += f" -c lock_timeout={settings.db.pool_timeout * 1000}"


def apply_sqlite_concurrency_pragmas(target, busy_timeout_seconds: int) -> None:
    """让 SQLite 能承受多线程并发访问。

    * ``journal_mode=WAL``：回滚日志模式下一个还开着的读事务就能把写请求逼到
      ``database is locked``（启动时多线程写库与各类读并行，首次能力同步曾因此失败）；
      WAL 下读不挡写，只有写与写排队。
    * ``busy_timeout``：排队等多久。pysqlite 自带的 5 秒对成批写入偏紧，沿用
      ``DB_POOL_TIMEOUT``，与 Postgres 分支的 ``lock_timeout`` 同一口径。

    内存库上 ``journal_mode`` 无效但无害，因此不为它分叉。
    """

    @event.listens_for(target, "connect")
    def _set_pragmas(dbapi_connection, _connection_record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={int(busy_timeout_seconds * 1000)}")
        finally:
            cursor.close()


engine = create_engine(DATABASE_URL, **engine_kwargs)

if DATABASE_URL.startswith("sqlite://"):
    apply_sqlite_concurrency_pragmas(engine, settings.db.pool_timeout)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency: a session closed after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
