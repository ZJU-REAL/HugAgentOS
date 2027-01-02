"""用户停止后，计划执行快照必须带「已中断」位，否则刷新会重新显示为执行中或已完成。"""

from types import SimpleNamespace

from core.chat.plans.service import PlanService


def _plan(status: str):
    return SimpleNamespace(
        plan_id="plan_1",
        title="示例计划",
        description="",
        status=status,
        steps=[
            SimpleNamespace(
                step_order=1,
                title="第一步",
                description="",
                expected_tools=[],
                expected_skills=[],
                status="success",
                result_summary="ok",
                ai_output="ok",
                tool_calls_log=[],
            )
        ],
    )


def test_cancelled_plan_snapshot_carries_cancelled_flag():
    snap = PlanService.build_execution_snapshot(
        _plan("cancelled"), completed_steps=1, total_steps=3, result_text=""
    )
    assert snap["cancelled"] is True
    assert snap["mode"] == "complete"
