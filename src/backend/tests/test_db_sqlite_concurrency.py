"""SQLite 并发回归：首次能力同步（123 项）曾有 4 项因 ``database is locked`` 失败。
缺省回滚日志下，一个开着的读事务就能挡住写；WAL 下读写互不阻塞。"""

import pytest
from core.foundation.db.engine import apply_sqlite_concurrency_pragmas
from sqlalchemy import create_engine, text


@pytest.mark.parametrize("on_disk", [True, False])
def test_connection_uses_wal_and_the_shared_wait_budget(tmp_path, on_disk):
    """内存库不落盘，journal_mode 对它无意义；设置不得因此报错。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'pragmas.db'}" if on_disk else "sqlite://")
    apply_sqlite_concurrency_pragmas(engine, 30)
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == (
            "wal" if on_disk else "memory"
        )
        assert connection.execute(text("PRAGMA busy_timeout")).scalar() == 30_000
    engine.dispose()


def test_a_write_commits_while_a_reader_is_open(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'configured.db'}")
    apply_sqlite_concurrency_pragmas(engine, 1)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE probe (value TEXT)"))
    reader = engine.raw_connection()
    try:
        # pysqlite 只在写语句前才隐式开事务，读锁要显式拿。
        reader.cursor().execute("BEGIN")
        reader.cursor().execute("SELECT value FROM probe").fetchall()
        with engine.begin() as writer:
            writer.execute(text("INSERT INTO probe VALUES ('written')"))
    finally:
        reader.rollback()
        reader.close()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT value FROM probe")).scalar() == "written"
    engine.dispose()
