"""失联作业对账、回调探测与时间戳时区的回归。

事故：沙箱解析不了默认回调地址，作业永远停在 pending，状态条因 naive UTC 多算 8 小时。
"""

import asyncio
from datetime import datetime, timedelta, timezone

import core.jobs.execution.callback as jobs_callback
import pytest
from core.foundation.db.models import Job


def run_reaper():
    async def run():
        owner.bind()
        return await job_lifecycle.reap_orphan_jobs()

    return asyncio.run(run())


import core.jobs.execution.callback as callback
import core.jobs.execution.owner as owner
import core.jobs.lifecycle as job_lifecycle


def _seed(Session, job_id: str, *, status: str, quiet_min: float, token: str = "tok") -> None:
    stale = datetime.now(timezone.utc) - timedelta(minutes=quiet_min)
    with Session() as db:
        db.add(
            Job(
                job_id=job_id,
                user_id="u1",
                chat_id="c1",
                status=status,
                created_at=stale,
                updated_at=stale,
                extra_data={"token": token},
            )
        )
        db.commit()


def _status(Session, job_id: str) -> str:
    with Session() as db:
        return str(db.query(Job).filter(Job.job_id == job_id).first().status)


# ── 孤儿对账 ────────────────────────────────────────────────────────────


def test_pending_job_without_driver_is_reaped(job_sessions):
    """runner 没起来的 pending 作业：过短闸即判失联，token 一并作废。"""
    _seed(job_sessions, "job_dead", status="pending", quiet_min=10)

    assert run_reaper() == 1
    assert _status(job_sessions, "job_dead") == "interrupted"
    with job_sessions() as db:
        row = db.query(Job).filter(Job.job_id == "job_dead").first()
        assert "token" not in (row.extra_data or {})  # 残留进程回来也写不动了
        assert "失联" in (row.error_message or "")
        assert "resume" in (row.error_message or "")  # 错误信息必须自带下一步


def test_running_job_uses_the_longer_silence_window(job_sessions):
    """running 用与驱动同一把静默闸：单项耗时很长但确实在跑的作业不该被收。"""
    _seed(job_sessions, "job_slow", status="running", quiet_min=8)
    assert run_reaper() == 0
    assert _status(job_sessions, "job_slow") == "running"

    _seed(job_sessions, "job_silent", status="running", quiet_min=20)
    assert run_reaper() == 1
    assert _status(job_sessions, "job_silent") == "interrupted"


def test_another_workers_live_lease_is_not_reaped(job_sessions):
    _seed(job_sessions, "job_live", status="running", quiet_min=30)
    with job_sessions() as db:
        row = db.query(Job).filter_by(job_id="job_live").one()
        row.extra_data = {
            "execution": {
                "attempt_id": "a",
                "owner": "other",
                "lease_until": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
            }
        }
        db.commit()
    assert run_reaper() == 0
    assert _status(job_sessions, "job_live") == "running"


# ── 回调地址探测 ────────────────────────────────────────────────────────


def test_unreachable_callback_refuses_to_start(monkeypatch):
    """一个都不通就必须当场失败。

    "启动成功但永远没有进度"是最贵的失败形态：用户会等上几个小时才发现什么都没发生。
    """
    monkeypatch.delenv("JOB_CALLBACK_URL", raising=False)

    async def fake_bash(cmd, *, session_id, user_id, timeout=60, sandbox_launch=None):
        return 0, "NONE\n", ""

    monkeypatch.setattr(jobs_callback, "run_bash", fake_bash)

    with pytest.raises(RuntimeError) as exc:
        asyncio.run(callback.resolve_callback_base(session_id="s", user_id="u"))
    assert "JOB_CALLBACK_URL" in str(exc.value)  # 报错要带修法


# ── 时间戳时区 ──────────────────────────────────────────────────────────


def test_job_timestamp_defaults_are_timezone_aware():
    """naive UTC 写进 timestamptz 会被按会话时区解释 —— 容器是 +08，作业一落库就"早 8 小时"。

    断言落在**默认值本身**上而不是落库后读回的值：SQLite 没有带时区的存储类型，读回一律
    是 naive，用它做判据等于什么都没锁。真正决定行为的是写进去的那个值带不带 tzinfo。
    """
    from core.foundation.db.models.job import _utcnow

    now = _utcnow()
    assert now.tzinfo is not None
    assert abs((now - datetime.now(timezone.utc)).total_seconds()) < 60

    for table, columns in (
        (Job.__table__, ("created_at", "updated_at")),
        (Job.__table__.metadata.tables["job_items"], ("updated_at",)),
        (Job.__table__.metadata.tables["job_calls"], ("created_at",)),
    ):
        for name in columns:
            col = table.c[name]
            assert col.default is not None, name
            # 比对行为而不是函数身份：models 包在不同 import 路径下会有各自的模块实例，
            # `is` 比较会假阴性。真正要锁的是"默认值算出来带 tzinfo"。
            assert col.default.arg(None).tzinfo is not None, name
            if col.onupdate is not None:
                assert col.onupdate.arg(None).tzinfo is not None, name
