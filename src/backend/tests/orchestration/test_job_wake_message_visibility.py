"""唤醒指令写给模型，不给用户看：落库带 hidden_in_chat，标记上线前的老消息靠前缀兜底过滤。"""

import asyncio

from core.foundation.db.models import ChatMessage
from tests.orchestration.test_job_wake_mode import _capture_started_runs, _seed, db_session  # noqa: F401


def test_finish_wake_message_is_marked_hidden(monkeypatch, db_session):
    _seed(db_session, chat_meta={"workflow_chat": True})
    _capture_started_runs(monkeypatch, db_session)

    import core.chat.worker.job_wakeup as job_wakeup

    assert asyncio.run(job_wakeup.wake_on_job_finish("job_1")) is True
    with db_session() as db:
        rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.chat_id == "chat_1", ChatMessage.role == "user")
            .all()
        )
        assert len(rows) == 1
        extra = rows[0].extra_data
    assert extra["hidden_in_chat"] is True, "唤醒指令没打标记 → 刷新后原文贴进对话"
    assert extra["system_wake"] == "job_finish"
    assert extra["_context_item"]["kind"] == "reminder"
    assert extra["_context_item"]["trust"] == "system"


class _Msg:
    def __init__(self, role, content, extra_data=None):
        self.role = role
        self.content = content
        self.extra_data = extra_data or {}


def test_message_list_filters_wake_messages():
    """消息列表接口的过滤谓词：带标记的、以及标记上线前落库的老消息，都不进聊天记录。"""
    from core.chat.operations.history import is_internal_message

    assert is_internal_message(_Msg("user", "转述一下", {"hidden_in_chat": True}))
    # 老消息（没有标记，只有开头那句）
    assert is_internal_message(
        _Msg("user", "[系统] 进度播报：你提交的批量作业「x」仍在后台运行。")
    )
    assert is_internal_message(_Msg("user", "[系统] 你先前提交的批量作业「x」已结束。"))
    # 真正的用户消息与助手回复一律照常显示
    assert not is_internal_message(_Msg("user", "帮我把这批问答记录分类"))
    assert not is_internal_message(_Msg("assistant", "[系统] 进度播报：……"))
