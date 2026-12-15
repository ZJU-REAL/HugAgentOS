"""``update_plan`` 工具描述必须自带调用节奏：并行发出、增量推进、全量才重写。

2026-08-14 压缩 prefill（commit 7578469f）把这段挪进系统提示词后，长任务里模型开头调
两次就再也不更新——工具描述贴着模型选工具的那一刻，系统提示词那节够不着。用测试钉住，
下次再瘦身会当场红。

工具描述由 AgentScope 从函数 docstring 生成，这里用桩 toolkit 直接读 docstring，不绑定
框架某个版本的注册接口。
"""

import pytest

from core.llm.tools.plan_update import register_plan_update_tool


class _CapturingToolkit:
    def __init__(self) -> None:
        self.functions: dict = {}

    def append(self, tool):
        fn = tool._func
        _kwargs = {"func_description": tool.description, "permission": getattr(tool, "dispatch_spec", None)}
        self.functions[fn.__name__] = fn


@pytest.fixture()
def update_plan_doc() -> str:
    toolkit = _CapturingToolkit()
    register_plan_update_tool(toolkit)
    fn = toolkit.functions.get("update_plan")
    assert fn is not None, "update_plan 没有注册进 toolkit"
    return fn.__doc__ or ""


def test_description_says_it_does_not_interrupt(update_plan_doc):
    """不说明"不会打断"，模型会把它当成需要等待确认的闸。"""
    assert "不会打断" in update_plan_doc


def test_description_demands_a_parallel_call(update_plan_doc):
    """单独调用 update_plan 会白烧一整轮往返——它必须搭另一个工具调用一起发。"""
    assert "不要单独调用" in update_plan_doc
    assert "并行" in update_plan_doc


def test_description_teaches_advance_and_full_rewrite(update_plan_doc):
    """推进只传增量 advance；新建或重写计划才传全量 steps。"""
    assert "advance" in update_plan_doc
    assert "steps" in update_plan_doc and "全量" in update_plan_doc
    assert "done" in update_plan_doc and "start" in update_plan_doc


def test_explanation_is_a_real_parameter():
    """理由必须是工具签名里的形参，不能借用 title。"""
    import inspect

    toolkit = _CapturingToolkit()
    register_plan_update_tool(toolkit)
    params = inspect.signature(toolkit.functions["update_plan"]).parameters
    assert "explanation" in params
    assert params["explanation"].default == ""
    for name in ("steps", "title", "advance", "done", "start"):
        assert params[name].default is not inspect.Parameter.empty, f"{name} 必须是可选参数"


def test_explanation_never_reaches_the_plan_bar_payload():
    """理由混进 plan_update 载荷就会污染用户可见的计划栏。"""
    from core.llm.tools.plan_update import apply_plan_update

    args = {
        "title": "做 PPT",
        "explanation": "因为第 4 步拆得太粗",
        "steps": [{"title": "读方案", "status": "completed"}],
    }
    expected = {"title": "做 PPT", "steps": [{"title": "读方案", "status": "completed"}]}
    assert apply_plan_update(None, args) == expected
    assert apply_plan_update(expected, {"advance": True, "explanation": "顺手"}) == expected


def _text(resp) -> str:
    block = resp.content[0]
    return block["text"] if isinstance(block, dict) else block.text


def test_return_is_one_short_line_and_tracks_increments():
    """回执一行就够：当前第几步、完成几步；增量调用接着上一份清单走。"""
    import asyncio

    toolkit = _CapturingToolkit()
    register_plan_update_tool(toolkit)
    fn = toolkit.functions["update_plan"]

    async def scenario():
        first = await fn(
            steps=[
                {"title": "读方案", "status": "in_progress"},
                {"title": "填内容页", "status": "pending"},
                {"title": "交付", "status": "pending"},
            ],
            title="做 PPT",
        )
        second = await fn(advance=True)
        last = await fn(done=[2, 3])
        return first, second, last

    first, second, last = asyncio.run(scenario())
    # The resolved full checklist rides on the result metadata for stream_main.
    assert [s["status"] for s in second.metadata["plan"]["steps"]] == ["completed", "in_progress", "pending"]
    first, second, last = _text(first), _text(second), _text(last)
    assert "\n" not in first
    assert "第 1/3 步「读方案」进行中（已完成 0/3）" in first
    assert "第 2/3 步「填内容页」进行中（已完成 1/3）" in second
    assert "计划已全部完成" in last and "直接写最终回复" in last


def test_incremental_call_without_a_plan_explains_the_fix():
    """还没有计划就推进 —— 回一句怎么改，而不是静默成功。"""
    import asyncio

    toolkit = _CapturingToolkit()
    register_plan_update_tool(toolkit)
    text = _text(asyncio.run(toolkit.functions["update_plan"](advance=True)))
    assert text.startswith("错误") and "steps" in text


def test_first_incremental_call_continues_the_stored_plan(monkeypatch):
    """唤醒轮：本轮第一次增量调用接着库里上一轮的清单走，只读一次库。"""
    import asyncio

    import core.chat.plan_progress as plan_progress

    reads = []

    def load(chat_id, db=None):
        reads.append(chat_id)
        return {
            "title": "批量分类",
            "steps": [{"title": "跑作业", "status": "in_progress"}, {"title": "导出", "status": "pending"}],
            "settled": False,
        }

    monkeypatch.setattr(plan_progress, "load_plan_progress", load)
    toolkit = _CapturingToolkit()
    register_plan_update_tool(toolkit, chat_id="chat_1")
    fn = toolkit.functions["update_plan"]

    async def scenario():
        return _text(await fn(done=[1])), _text(await fn(start=2))

    first, second = asyncio.run(scenario())
    assert reads == ["chat_1"]

    # A turn that starts with a full list never needs the stored plan.
    reads.clear()
    toolkit = _CapturingToolkit()
    register_plan_update_tool(toolkit, chat_id="chat_1")
    asyncio.run(toolkit.functions["update_plan"](steps=[{"title": "读", "status": "in_progress"}]))
    assert reads == []
    assert "已完成 1/2" in first
    assert "第 2/2 步「导出」进行中" in second


def test_prompt_section_and_tool_agree_on_the_cadence(update_plan_doc):
    """系统提示词那节和工具描述要给出同一条口径，否则两处互相抵消。"""
    from core.llm.tools.plan_update import build_plan_update_prompt_section

    section = build_plan_update_prompt_section()
    assert "advance" in section and "advance" in update_plan_doc
    assert "不要单独调用" in section


def test_wrap_up_closes_the_plan_and_reports_what_is_left():
    """收尾工具：没列进 not_done 的步骤全部完成，结果带全量清单给计划栏；没清单时什么都不推。"""
    import asyncio

    toolkit = _CapturingToolkit()
    register_plan_update_tool(toolkit)
    update_plan, wrap_up = toolkit.functions["update_plan"], toolkit.functions["wrap_up"]

    async def scenario():
        empty = await wrap_up()
        await update_plan(steps=[
            {"title": "查资讯库", "status": "in_progress"},
            {"title": "查互联网", "status": "pending"},
            {"title": "整合输出", "status": "pending"},
        ])
        partial = await wrap_up(not_done=[2])
        full = await wrap_up()
        return empty, partial, full

    empty, partial, full = asyncio.run(scenario())
    assert not (empty.metadata or {}).get("plan") and "不用收尾" in _text(empty)
    assert [s["status"] for s in partial.metadata["plan"]["steps"]] == ["completed", "pending", "completed"]
    assert "第 2 步未完成" in _text(partial) and "不要再调用任何工具" in _text(partial)
    assert all(s["status"] == "completed" for s in full.metadata["plan"]["steps"])
