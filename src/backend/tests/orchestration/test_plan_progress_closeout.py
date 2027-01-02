"""计划栏必须由服务端收尾，哪怕没有标签页在看（chat_20260818_222214_xdpmo8 停在 2/5）。

还有活着的作业就先不收；收尾只改 settled，不伪造步骤状态。
"""

import pytest
from core.foundation.db.models import ChatSession, Job
from sqlalchemy.orm import sessionmaker
from tests.db_support import memory_engine, share_factory

PLAN_5 = {
    "title": "问答记录分类",
    "steps": [
        {"title": "读取表格", "status": "completed"},
        {"title": "写作业脚本", "status": "completed"},
        {"title": "跑批量作业", "status": "in_progress"},
        {"title": "导出结果写 Excel", "status": "pending"},
        {"title": "验证与修正", "status": "pending"},
    ],
}


@pytest.fixture()
def db_session(monkeypatch):
    engine = memory_engine()
    Session = sessionmaker(bind=engine)
    share_factory(monkeypatch, Session)

    import core.chat.plans.progress as pp_mod

    monkeypatch.setattr(pp_mod, "SessionLocal", Session, raising=False)

    with Session() as db:
        db.add(ChatSession(chat_id="chat_1", user_id="u1", title="批量分类", extra_data={}))
        db.commit()
    return Session


def test_settle_does_not_fake_completion(db_session):
    """收尾只表示"没有下一轮了"，绝不能把没做的步骤改成 completed。"""
    from core.chat.plans.progress import (
        load_plan_progress,
        save_plan_progress,
        settle_plan_progress,
    )

    save_plan_progress("chat_1", PLAN_5)
    settle_plan_progress("chat_1")
    got = load_plan_progress("chat_1")
    assert got["settled"] is True
    assert [s["status"] for s in got["steps"]] == [
        "completed",
        "completed",
        "in_progress",
        "pending",
        "pending",
    ], "收尾把步骤状态改了 —— 计划栏会谎报完成"


def test_new_user_turn_clears_the_plan(db_session):
    """用户开了新一轮 → 上一段任务的计划栏作废，不该在新任务上空转。"""
    from core.chat.plans.progress import clear_plan_progress, load_plan_progress, save_plan_progress

    save_plan_progress("chat_1", PLAN_5)
    with db_session() as db:
        clear_plan_progress(db, "chat_1")
        db.commit()
    assert load_plan_progress("chat_1") is None


def test_live_job_blocks_settling(db_session):
    """作业还在后台跑 → 本轮结束不收尾（交付轮还会来更新它）。"""
    from core.chat.plans.progress import chat_has_live_job

    assert chat_has_live_job("chat_1") is False
    with db_session() as db:
        db.add(
            Job(
                job_id="job_1",
                user_id="u1",
                chat_id="chat_1",
                name="分类",
                status="running",
                script_path="/w/x.py",
                script_text="x",
                sandbox_session_id="chat_1",
            )
        )
        db.commit()
    assert chat_has_live_job("chat_1") is True

    with db_session() as db:
        db.query(Job).filter(Job.job_id == "job_1").update({"status": "completed"})
        db.commit()
    assert chat_has_live_job("chat_1") is False


def test_finish_wake_prompt_reads_the_checklist_back(db_session):
    """终态唤醒必须把清单原样念给模型，并把收尾排在交付之前。"""
    from core.chat.plans.progress import save_plan_progress
    from core.chat.worker.job_wakeup import _wake_prompt
    from core.foundation.db.models import Job as JobModel

    save_plan_progress("chat_1", PLAN_5)
    from core.chat.plans.progress import load_plan_progress

    job = JobModel(job_id="job_1", name="问答记录分类", status="completed")
    prompt = _wake_prompt(
        job, {"total": 265, "done": 265, "remaining": 0}, load_plan_progress("chat_1")
    )

    assert "update_plan" in prompt
    assert "跑批量作业" in prompt and "in_progress" in prompt, "清单没念出来，模型只能凭记忆重建"
    # 收尾要排在交付指令之前
    assert prompt.index("update_plan") < prompt.index("最终交付")
