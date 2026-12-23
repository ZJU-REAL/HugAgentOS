"""``update_plan`` / ``wrap_up`` 工具：调用节奏写在描述里，回执一行，清单随结果带走。"""

import inspect

import pytest
from core.llm.tools.plan_update import (
    build_plan_update_prompt_section,
    register_plan_update_tool,
)
from tests.llm.conftest import FakeToolkit, tool_texts


@pytest.fixture
def tools():
    toolkit = FakeToolkit()
    register_plan_update_tool(toolkit)
    return toolkit.tools


def _steps(*titles):
    statuses = ["in_progress"] + ["pending"] * (len(titles) - 1)
    return [{"title": t, "status": s} for t, s in zip(titles, statuses)]


def _result(response):
    [text] = tool_texts(response)
    plan = (response.metadata or {}).get("plan")
    return text, plan and [step["status"] for step in plan["steps"]]


def test_description_teaches_the_calling_cadence(tools):
    """2026-08-14 压缩 prefill（commit 7578469f）把这段挪进系统提示词后，长任务里模型开头调
    两次就再也不更新——工具描述贴着模型选工具的那一刻，系统提示词那节够不着。"""
    doc = tools["update_plan"].__doc__
    for phrase in ("不会打断", "不要单独调用", "并行", "advance", "steps", "全量", "done", "start"):
        assert phrase in doc
    section = build_plan_update_prompt_section()
    assert "advance" in section and "不要单独调用" in section
    parameters = inspect.signature(tools["update_plan"]).parameters
    assert set(parameters) >= {"steps", "title", "advance", "done", "start", "explanation"}
    assert all(p.default is not inspect.Parameter.empty for p in parameters.values())


async def test_return_is_one_short_line_and_tracks_increments(tools):
    update_plan = tools["update_plan"]
    text, plan = _result(await update_plan(advance=True))
    assert text.startswith("错误") and "steps" in text and plan is None

    text, _ = _result(await update_plan(steps=_steps("读方案", "填内容页", "交付"), title="PPT"))
    assert "\n" not in text and "第 1/3 步「读方案」进行中（已完成 0/3）" in text
    # The resolved full checklist rides on the result metadata for stream_main.
    text, plan = _result(await update_plan(advance=True))
    assert "第 2/3 步「填内容页」进行中（已完成 1/3）" in text
    assert plan == ["completed", "in_progress", "pending"]
    text, _ = _result(await update_plan(done=[2, 3]))
    assert "计划已全部完成" in text and "直接写最终回复" in text


async def test_first_incremental_call_continues_the_stored_plan(monkeypatch):
    """唤醒轮：本轮第一次增量调用接着库里上一轮的清单走，只读一次库；全量开头的一轮不读。"""
    reads = []
    stored = {"title": "批量分类", "steps": _steps("跑作业", "导出"), "settled": False}
    monkeypatch.setattr(
        "core.chat.plan_progress.load_plan_progress",
        lambda chat_id, db=None: reads.append(chat_id) or stored,
    )

    def fresh():
        toolkit = FakeToolkit()
        register_plan_update_tool(toolkit, chat_id="chat_1")
        return toolkit.tools["update_plan"]

    update_plan = fresh()
    assert "已完成 1/2" in _result(await update_plan(done=[1]))[0]
    assert "第 2/2 步「导出」进行中" in _result(await update_plan(start=2))[0]
    await fresh()(steps=_steps("读"))
    assert reads == ["chat_1"]


async def test_wrap_up_closes_the_plan_and_reports_what_is_left(tools):
    wrap_up = tools["wrap_up"]
    text, plan = _result(await wrap_up())
    assert plan is None and "不用收尾" in text
    await tools["update_plan"](steps=_steps("查资讯库", "查互联网", "整合输出"))
    text, plan = _result(await wrap_up(not_done=[2]))
    assert plan == ["completed", "pending", "completed"]
    assert "第 2 步未完成" in text and "不要再调用任何工具" in text
    assert _result(await wrap_up())[1] == ["completed"] * 3
