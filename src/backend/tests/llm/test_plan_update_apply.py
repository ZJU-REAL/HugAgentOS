"""``apply_plan_update``：增量推进和全量重写最后都是同一份全量清单。

工具体解析、停滞提醒和 task_monitor 的重放都走这些函数，所以这里锁住的语义处处一致：
前端和 ``plan_update`` 事件看到的永远是全量清单。
"""

import pytest

from core.llm.tools.plan_update import (
    apply_plan_update,
    apply_wrap_up,
    close_plan_at_turn_end,
    replay_plan_calls,
)


def _plan(*statuses, title="做 PPT"):
    return {
        "title": title,
        "steps": [{"title": f"第 {i} 步", "status": s} for i, s in enumerate(statuses, start=1)],
    }


def _statuses(plan):
    return [s["status"] for s in plan["steps"]]


def test_advance_moves_to_the_next_pending_step():
    got = apply_plan_update(_plan("completed", "in_progress", "pending"), {"advance": True})
    assert _statuses(got) == ["completed", "completed", "in_progress"]
    assert got["title"] == "做 PPT"


def test_advance_on_the_last_step_completes_the_plan():
    got = apply_plan_update(_plan("completed", "completed", "in_progress"), {"advance": True})
    assert _statuses(got) == ["completed", "completed", "completed"]


def test_advance_without_a_running_step_starts_the_first_pending():
    got = apply_plan_update(_plan("completed", "pending", "pending"), {"advance": True})
    assert _statuses(got) == ["completed", "in_progress", "pending"]


def test_advance_wraps_to_an_earlier_pending_step():
    """进行中的是最后一步、前面还有落下的待办 → 回头开始那一步。"""
    got = apply_plan_update(_plan("pending", "completed", "in_progress"), {"advance": True})
    assert _statuses(got) == ["in_progress", "completed", "completed"]


def test_done_and_start_together():
    got = apply_plan_update(
        _plan("in_progress", "pending", "pending", "pending"), {"done": [1, 2], "start": 4}
    )
    assert _statuses(got) == ["completed", "completed", "pending", "in_progress"]


def test_start_sends_the_previous_running_step_back_to_pending():
    got = apply_plan_update(_plan("completed", "in_progress", "pending"), {"start": 3})
    assert _statuses(got) == ["completed", "pending", "in_progress"]


def test_start_wins_over_advance():
    got = apply_plan_update(_plan("in_progress", "pending", "pending"), {"advance": True, "start": 3})
    assert _statuses(got) == ["pending", "pending", "in_progress"]


def test_lenient_index_shapes():
    """模型可能把序号传成字符串；能读懂就接住。"""
    got = apply_plan_update(_plan("in_progress", "pending", "pending"), {"done": "[1]", "start": "2"})
    assert _statuses(got) == ["completed", "in_progress", "pending"]
    got = apply_plan_update(_plan("in_progress", "pending"), {"done": 1})
    assert _statuses(got) == ["completed", "pending"]


@pytest.mark.parametrize("args", [{"done": [0]}, {"done": [4]}, {"start": 9}, {"start": -1}, {"done": ["x"]}])
def test_out_of_range_or_malformed_indexes_are_rejected(args):
    with pytest.raises(ValueError):
        apply_plan_update(_plan("in_progress", "pending", "pending"), args)


@pytest.mark.parametrize("prev", [None, {}, {"title": "空", "steps": []}])
def test_increment_without_a_plan_asks_for_steps(prev):
    with pytest.raises(ValueError, match="steps"):
        apply_plan_update(prev, {"advance": True})


def test_several_running_steps_are_normalised_to_one():
    got = apply_plan_update(None, _plan("in_progress", "in_progress", "pending"))
    assert _statuses(got) == ["in_progress", "pending", "pending"]


def test_steps_replace_the_plan_and_keep_the_title():
    prev = _plan("completed", "in_progress", title="原标题")
    got = apply_plan_update(
        prev,
        {"steps": [{"title": "新一步", "status": "in_progress"}], "advance": True, "done": [2]},
    )
    assert got == {"title": "原标题", "steps": [{"title": "新一步", "status": "in_progress"}]}
    renamed = apply_plan_update(prev, {"title": "新标题"})
    assert renamed["title"] == "新标题" and renamed["steps"] == prev["steps"]


def test_json_string_arguments_and_stored_plan_shape():
    """供应商可能把参数整段当字符串回传；库里的清单带 settled 等额外字段。"""
    stored = {**_plan("in_progress", "pending"), "settled": False, "updated_at": "x"}
    got = apply_plan_update(stored, '{"advance": true}')
    assert got == {"title": "做 PPT", "steps": [
        {"title": "第 1 步", "status": "completed"},
        {"title": "第 2 步", "status": "in_progress"},
    ]}


def test_invalid_steps_are_rejected():
    with pytest.raises(ValueError):
        apply_plan_update(None, {"steps": [{"title": ""}]})
    with pytest.raises(ValueError):
        apply_plan_update(None, "not json")


def test_wrap_up_completes_everything_but_not_done():
    got = apply_wrap_up(_plan("in_progress", "pending", "pending"), {"not_done": [2]})
    assert _statuses(got) == ["completed", "pending", "completed"]
    got = apply_wrap_up(_plan("completed", "in_progress"), {"not_done": [2]})
    assert _statuses(got) == ["completed", "pending"]
    assert _statuses(apply_wrap_up(_plan("in_progress", "pending"), {})) == ["completed", "completed"]


def test_wrap_up_needs_a_plan_and_valid_indexes():
    with pytest.raises(ValueError):
        apply_wrap_up(None, {})
    with pytest.raises(ValueError):
        apply_wrap_up(_plan("in_progress"), {"not_done": [3]})


def test_replay_applies_each_tool_in_order_and_skips_bad_calls():
    calls = [
        ("update_plan", {"advance": True}),  # no plan yet → skipped
        ("update_plan", {"steps": [{"title": "a", "status": "in_progress"}, {"title": "b"}, {"title": "c"}]}),
        ("update_plan", {"start": 9}),  # out of range → skipped
        ("update_plan", '{"advance": true}'),
        ("wrap_up", {"not_done": [3]}),
    ]
    assert _statuses(replay_plan_calls(calls)) == ["completed", "completed", "pending"]
    assert replay_plan_calls([]) is None


def test_turn_end_closes_steps_the_answer_itself_finished():
    """模型没调 wrap_up 就写完了回答：后面"输出结论"这类推进不了的待办步骤也一起收尾。"""
    got = close_plan_at_turn_end(
        _plan("completed", "in_progress", "pending", "pending"), wrapped_up=False, job_live=False
    )
    assert _statuses(got) == ["completed"] * 4


def test_turn_end_keeps_what_wrap_up_left_and_finished_plans():
    left = apply_wrap_up(_plan("completed", "in_progress", "pending"), {"not_done": [3]})
    assert close_plan_at_turn_end(left, wrapped_up=True, job_live=False) is None
    assert close_plan_at_turn_end(_plan("completed", "completed"), wrapped_up=False, job_live=False) is None
    assert close_plan_at_turn_end(None, wrapped_up=False, job_live=False) is None


def test_turn_end_with_a_live_job_only_closes_the_last_running_step():
    assert close_plan_at_turn_end(
        _plan("completed", "in_progress", "pending"), wrapped_up=False, job_live=True
    ) is None
    got = close_plan_at_turn_end(_plan("completed", "in_progress"), wrapped_up=False, job_live=True)
    assert _statuses(got) == ["completed", "completed"]
