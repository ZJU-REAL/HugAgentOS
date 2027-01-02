"""批量作业的进度必须到得了前端工具卡：曾因 sub_type="progress" 被折叠吞掉，54 分钟没有更新。"""

from typing import Any, Dict, List

import pytest


@pytest.fixture()
def pushed(monkeypatch) -> List[Dict[str, Any]]:
    """截获 _subagent_stream 旁路上真正被推出去的事件。"""
    from core.agent.subagents import stream as _subagent_stream

    events: List[Dict[str, Any]] = []
    monkeypatch.setattr(_subagent_stream, "is_active", lambda chat_id: True)
    monkeypatch.setattr(_subagent_stream, "push", lambda chat_id, payload: events.append(payload))
    return events


def test_ui_progress_carries_numbers_and_dodges_the_swallowed_sub_type(pushed):
    import core.jobs.notifications as job_runtime

    job_runtime.emit_ui_progress(
        "chat_1",
        "job_1",
        "补全展品",
        {
            "total": 568,
            "settled": 128,
            "done": 120,
            "failed": 3,
            "not_found": 5,
            "running": 8,
            "pending": 432,
        },
    )

    assert len(pushed) == 1
    ev = pushed[0]
    # 用 "progress" 就会在 workflow 里被折叠成 model_progress、永远到不了前端
    assert ev["sub_type"] == "job_progress"
    assert (ev["total"], ev["settled"], ev["failed"]) == (568, 128, 3)
    # 前端据此把进度贴到 run_job 那张卡上（拿不到 tool_call_id 时按工具名回退）
    assert ev["parent_tool_name"] == "run_job"


def test_ui_progress_binds_to_the_current_tool_call(pushed):
    import core.jobs.notifications as job_runtime
    from core.foundation.harness.tool_call_context import CURRENT_TOOL_CALL_ID

    token = CURRENT_TOOL_CALL_ID.set("call_abc")
    try:
        job_runtime.emit_ui_progress("chat_1", "job_1", "", {"total": 10, "settled": 1})
    finally:
        CURRENT_TOOL_CALL_ID.reset(token)

    assert pushed[0]["parent_tool_id"] == "call_abc"
