"""同会话重复作业：默认拦下并给出出路，replace 先停旧再跑新。"""

import asyncio
import inspect
import json
import re

import core.foundation.db.engine as db_engine
import core.jobs.lifecycle as job_lifecycle
import pytest
from core.agent.assembly.prompts.workflow_mode import workflow_mode_section
from core.foundation.db.models import Job
from sqlalchemy.orm import sessionmaker
from tests.db_support import memory_engine


@pytest.fixture()
def db_session(monkeypatch):
    engine = memory_engine()
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(db_engine, "SessionLocal", Session)
    return Session


class _Toolkit:
    """够用的假 toolkit：只把注册进来的函数抓出来直接调。"""

    def __init__(self):
        self.fn = None

    def append(self, tool):
        fn = tool._func
        self.fn = fn


def _make_tool(monkeypatch, db_session, cancelled: list):
    from core.agent.tools import job_tool
    from core.agent.tools.job_tool import job_operations

    # 真正启动作业的部分全部打桩：这里只验冲突策略，不碰沙箱
    async def fake_cancel(job_id, *, user_id):
        cancelled.append(job_id)
        with db_session() as db:
            row = db.query(Job).filter(Job.job_id == job_id).first()
            if row:
                row.status = "cancelled"
                db.commit()
        return True

    async def fake_sbx_bash(cmd, *, session_id, user_id, timeout=60, sandbox_launch=None):
        import base64

        return 0, base64.b64encode(b"print(1)").decode(), ""

    async def fake_start(submission, **kw):
        return "job_new"

    monkeypatch.setattr(job_lifecycle, "cancel_job", fake_cancel)
    import core.jobs.execution.files as files

    monkeypatch.setattr(files, "run_bash", fake_sbx_bash)
    monkeypatch.setattr(job_lifecycle, "start_job", fake_start)

    tk = _Toolkit()
    job_tool.register_run_job(
        tk,
        job_operations(
            user_id="u1",
            chat_id="chat_1",
            sandbox_session_id="sbx_1",
            allowed_tools=["internet_search"],
            model_name="m",
            model_provider_id="p",
        ),
    )
    return tk.fn


def _seed_live_job(db_session, job_id="job_old", status="running"):
    with db_session() as db:
        db.add(
            Job(
                job_id=job_id,
                user_id="u1",
                chat_id="chat_1",
                name="旧作业",
                status=status,
                script_path="/w/a.py",
                script_text="x",
                sandbox_session_id="sbx_1",
            )
        )
        db.commit()


def _payload(resp):
    """把 ToolResponse 的文本块拼回 JSON —— 块可能是 dict 也可能是带 .text 的对象。"""
    text = ""
    for blk in getattr(resp, "content", []) or []:
        text += (
            blk.get("text", "") if isinstance(blk, dict) else str(getattr(blk, "text", "") or "")
        )
    assert text, f"工具没有返回文本内容: {resp!r}"
    return json.loads(text)


def test_default_blocks_but_hands_back_every_exit(monkeypatch, db_session):
    """默认拦下时必须把出路说全 —— 只说"不行"等于把调用方逼进死胡同。"""
    cancelled: list = []
    fn = _make_tool(monkeypatch, db_session, cancelled)
    _seed_live_job(db_session)

    out = _payload(asyncio.run(fn(action="start", script_path="/w/a.py", name="新作业")))

    assert out["ok"] is False
    assert out["job_id"] == "job_old"
    assert "replace" in out["error"] and "resume" in out["error"] and "parallel" in out["error"]
    assert cancelled == [], "默认分支不该动旧作业"


def test_replace_cancels_old_then_starts(monkeypatch, db_session):
    """换了脚本要重跑 —— 这条路必须真的通，且旧作业确实被停掉。"""
    cancelled: list = []
    fn = _make_tool(monkeypatch, db_session, cancelled)
    _seed_live_job(db_session)

    out = _payload(
        asyncio.run(
            fn(
                action="start",
                script_path="/w/a.py",
                name="新作业",
                wait=False,
                on_conflict="replace",
            )
        )
    )

    assert out["ok"] is True and out["job_id"] == "job_new"
    assert cancelled == ["job_old"], "replace 必须先停掉旧作业，否则又是两份并存"


def test_prompt_states_the_real_background_default(monkeypatch, db_session):
    """事故 82febb85：默认值改成后台跑，提示词仍写「默认 wait=True」，整轮阻塞了 397 秒。"""
    run_job = _make_tool(monkeypatch, db_session, [])
    assert inspect.signature(run_job).parameters["wait"].default is False
    assert re.search(r"`wait`\s*默认\s*`?false`?", workflow_mode_section(), re.IGNORECASE)
    assert not re.search(r"wait\s*=\s*true`?\s*（默认", workflow_mode_section(), re.IGNORECASE)
