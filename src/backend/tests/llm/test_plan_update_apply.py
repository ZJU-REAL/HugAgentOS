"""``apply_plan_update``：增量推进和全量重写最后都是同一份全量清单。

工具体解析、停滞提醒和 task_monitor 的重放都走这些函数，所以这里锁住的语义处处一致：
前端和 ``plan_update`` 事件看到的永远是全量清单。
"""

import pytest
from core.agent.tools.plan_update import (
    apply_plan_update,
    apply_wrap_up,
    close_plan_at_turn_end,
    replay_plan_calls,
)

_STATUS = {"x": "completed", ">": "in_progress", ".": "pending"}


def _plan(marks, title="做 PPT"):
    """``x>.`` 依次是已完成、进行中、待办的步骤。"""
    steps = [{"title": f"第 {i} 步", "status": _STATUS[m]} for i, m in enumerate(marks, start=1)]
    return {"title": title, "steps": steps}


def _marks(plan):
    marks = {status: mark for mark, status in _STATUS.items()}
    return "".join(marks[step["status"]] for step in plan["steps"])


@pytest.mark.parametrize(
    "before,args,after",
    [
        ("x>.", {"advance": True}, "xx>"),
        ("xx>", {"advance": True}, "xxx"),
        ("x..", {"advance": True}, "x>."),
        (".x>", {"advance": True}, ">xx"),  # 前面还有落下的待办 → 回头开始那一步
        (">...", {"done": [1, 2], "start": 4}, "xx.>"),
        ("x>.", {"start": 3}, "x.>"),  # 原来进行中的退回待办
        (">..", {"advance": True, "start": 3}, "..>"),  # start 优先于 advance
        (">..", {"done": "[1]", "start": "2"}, "x>."),  # 模型可能把序号传成字符串
        (">.", {"done": 1}, "x."),
        (">.", '{"advance": true}', "x>"),  # 供应商可能把参数整段当字符串回传
    ],
)
def test_increments_resolve_to_a_full_plan(before, args, after):
    stored = {**_plan(before), "settled": False, "updated_at": "x"}  # 库里的清单带额外字段
    assert apply_plan_update(stored, args) == _plan(after)


@pytest.mark.parametrize(
    "previous,args",
    [
        *((_plan(">.."), {"done": done}) for done in ([0], [4], ["x"])),
        *((_plan(">.."), {"start": start}) for start in (9, -1)),
        *((empty, {"advance": True}) for empty in (None, {}, {"title": "空", "steps": []})),
        (None, {"steps": [{"title": ""}]}),
        (None, "not json"),
    ],
)
def test_calls_that_cannot_apply_are_rejected(previous, args):
    with pytest.raises(ValueError):
        apply_plan_update(previous, args)


def test_steps_replace_the_plan_and_keep_the_title():
    previous = _plan("x>", title="原标题")
    steps = [{"title": "新一步", "status": "in_progress"}]
    # 理由混进清单就会污染用户可见的计划栏。
    args = {"steps": steps, "advance": True, "done": [2], "explanation": "拆得太粗"}
    assert apply_plan_update(previous, args) == {"title": "原标题", "steps": steps}
    assert apply_plan_update(previous, {"title": "新标题"}) == _plan("x>", title="新标题")
    assert _marks(apply_plan_update(None, _plan(">>."))) == ">.."  # 只留一个进行中


def test_wrap_up_completes_everything_but_not_done():
    for before, not_done, after in ((">..", [2], "x.x"), ("x>", [2], "x."), (">.", None, "xx")):
        args = {"not_done": not_done} if not_done else {}
        assert _marks(apply_wrap_up(_plan(before), args)) == after
    for plan, args in ((None, {}), (_plan(">"), {"not_done": [3]})):
        with pytest.raises(ValueError):
            apply_wrap_up(plan, args)


def test_replay_applies_each_tool_in_order_and_skips_bad_calls():
    calls = [
        ("update_plan", {"advance": True}),  # no plan yet → skipped
        ("update_plan", _plan(">..")),
        ("update_plan", {"start": 9}),  # out of range → skipped
        ("update_plan", '{"advance": true}'),
        ("wrap_up", {"not_done": [3]}),
    ]
    assert _marks(replay_plan_calls(calls)) == "xx."
    assert replay_plan_calls([]) is None


@pytest.mark.parametrize(
    "marks,wrapped_up,job_live,closed",
    [
        # 模型没调 wrap_up 就写完了回答：后面推进不了的待办步骤也一起收尾。
        ("x>..", False, False, "xxxx"),
        ("xx.", True, False, None),
        ("xx", False, False, None),
        ("", False, False, None),
        # 作业还在跑：只收尾最后一个进行中的步骤。
        ("x>.", False, True, None),
        ("x>", False, True, "xx"),
    ],
)
def test_turn_end_closes_only_what_the_answer_finished(marks, wrapped_up, job_live, closed):
    plan = _plan(marks) if marks else None
    result = close_plan_at_turn_end(plan, wrapped_up=wrapped_up, job_live=job_live)
    assert (result and _marks(result)) == closed
