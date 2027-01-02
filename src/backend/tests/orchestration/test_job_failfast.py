"""批量作业「跑了等于没跑」的回归（事故 trace 00f82fc8 / job_816883c4247c455f）。

模型把台账建在 seed 列表上、却把原始业务列表交给 job.map，265 项瞬间全挂仍报 completed。
因此：连续同类脚本异常要整体中止；终态以台账为准；前台等待超时要转后台。
"""

import asyncio

import core.jobs.execution.supervisor as jobs_supervisor
import pytest
from tests.orchestration.job_sdk_test_support import _logs, _updates, sdk  # noqa: F401

# ── ① job.map 预检：脚本级 bug 必须当场中止 ──────────────────────────


def test_map_aborts_when_every_item_hits_the_same_script_bug(sdk):
    """事故原型：seed 一份、map 另一份 → 每项 KeyError('payload')。

    必须整体中止，而不是把同一个错误安静地重复 265 遍再报"全部处理完成"。
    """
    records = [{"idx": i, "标题": f"t{i}"} for i in range(265)]
    seen = []

    def classify(item):
        seen.append(item)
        payload = item["payload"]  # records 里没有这个字段
        return {"分类": payload["标题"]}

    with pytest.raises(Exception) as err:
        sdk["job"].map(records, classify, concurrency=8)

    assert type(err.value).__name__ == "JobError", "中止要用 SDK 自己的 JobError"
    assert len(seen) == 2, "预检只该试两项，剩下 263 项一次都不许跑"

    msg = str(err.value)
    assert "KeyError" in msg, "得把真正的异常带出去"
    assert "payload" in msg and "seed" in msg, "要点名 seed/map 传了两份不同列表这个常见根因"
    assert "Traceback" in msg, "模型需要行号才能自己改脚本"


def test_map_does_not_abort_on_a_single_bad_row(sdk):
    """一行脏数据不该拖垮全批 —— 异常隔离仍是 map 的核心契约。"""

    def fn(item):
        if item["seq"] == 0:
            raise KeyError("这行确实缺字段")
        return {"ok": 1}

    sdk["job"].map([{"seq": i} for i in range(6)], fn, concurrency=2)

    ups = _updates(sdk)
    assert len(ups) == 6, "六项都要落账"
    assert sorted(u["status"] for u in ups) == ["done"] * 5 + ["failed"]


def test_map_does_not_abort_on_non_script_exceptions(sdk):
    """工具 503 / 配额打爆是环境问题，整批全挂也不该判成脚本写错。"""

    def boom(it):
        raise RuntimeError("搜索工具 503")

    sdk["job"].map([{"seq": i} for i in range(5)], boom, concurrency=2)

    ups = _updates(sdk)
    assert len(ups) == 5 and all(u["status"] == "failed" for u in ups)
    assert any("首个失败项" in m for m in _logs(sdk)), "留痕的老契约不能丢"


def test_map_runs_every_item_exactly_once(sdk):
    """预检那两项不能在并发池里再跑一遍 —— 重复调用就是重复烧钱。"""
    seen = []
    sdk["job"].map(
        [{"seq": i} for i in range(7)],
        lambda it: (seen.append(it["seq"]), {"ok": 1})[1],
        concurrency=3,
    )
    assert sorted(seen) == list(range(7))


# ── ② 终态判定：台账说了算，不是退出码说了算 ─────────────────────────


def _mk_job(db, job_id="job_t1"):
    from core.foundation.db.models import Job

    job = Job(job_id=job_id, user_id="u1", chat_id="c1", name="t", status="running")
    db.add(job)
    db.commit()
    return job


def _mk_items(db, job_id, statuses):
    from core.foundation.db.models import JobItem

    for i, st in enumerate(statuses):
        db.add(JobItem(job_id=job_id, item_key=f"k{i}", status=st))
    db.commit()


@pytest.mark.parametrize(
    "statuses, expected",
    [
        (["pending"] * 5, "failed"),  # 事故原型：一项都没回写
        (["failed"] * 5, "failed"),  # 每项都抛，同样是白跑
        (["pending", "failed", "pending"], "failed"),
        (["done", "pending", "pending"], "completed"),  # 有产出就不判失败，剩余量另有提示
        (["not_found"] * 3, "completed"),  # 查无是合法结论
        (["needs_review"] * 3, "completed"),  # 有意送审也是合法结论
        ([], "completed"),  # 压根没建台账的脚本不归这条管
    ],
)
def test_finish_downgrades_completed_when_nothing_was_produced(db_session, statuses, expected):
    from core.jobs.store import JobService

    _mk_job(db_session, "job_x")
    _mk_items(db_session, "job_x", statuses)

    svc = JobService(db_session)
    svc.finish("job_x", "completed")

    job = svc.get("job_x")
    assert job.status == expected
    if expected == "failed":
        assert job.error_message and "无一产出结果" in job.error_message


def test_set_wake_on_finish_flips_start_params(db_session):
    """前台转后台后要有人叫醒会话播报，标记必须真的落库。"""
    from core.jobs.store import JobService

    job = _mk_job(db_session, "job_z")
    job.extra_data = {"start_params": {"wake_on_finish": False, "model_name": "m"}}
    db_session.commit()

    svc = JobService(db_session)
    svc.set_wake_on_finish("job_z", True)

    params = svc.get("job_z").extra_data["start_params"]
    assert params["wake_on_finish"] is True
    assert params["model_name"] == "m", "别把同级的其它启动参数冲掉"


# ── ③ 前台等待封顶：超时转后台，不是继续阻塞 ─────────────────────────


@pytest.mark.asyncio
async def test_run_and_wait_detaches_instead_of_blocking_forever(monkeypatch):
    """wait=True 撞上长作业时，等够上限就把对话还给用户，作业继续在后台跑。"""
    from types import SimpleNamespace

    import core.jobs.execution.owner as owner
    import core.jobs.execution.supervisor as supervisor
    import core.jobs.lifecycle as job_lifecycle

    owner.bind()

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_drive(job_row_id, *, chat_id):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return {"status": "completed"}

    task = asyncio.create_task(fake_drive("job_d", chat_id="c1"))
    monkeypatch.setattr(jobs_supervisor.process_state(), 'entries', {"job_d": SimpleNamespace(task=task)})

    res = await job_lifecycle.run_and_wait("job_d", detach_after=0.05)

    assert res == {"status": "detached"}
    assert started.is_set()
    await asyncio.sleep(0.05)
    assert not cancelled.is_set(), "转后台 ≠ 取消作业，它必须继续跑"
    assert "job_d" in supervisor.process_state().entries, "还在跑就得留在活跃表里，否则重复提交拦不住"

    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
