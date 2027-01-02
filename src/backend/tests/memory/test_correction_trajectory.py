"""Multi-turn correction evidence for procedural memory."""

from datetime import datetime, timedelta

import pytest
from core.foundation.db.models import ChatMessage, ChatSession, UserShadow
from core.foundation.db.repository import ChatMessageRepository
from core.memory.writing.trajectory import is_verified_correction


@pytest.mark.parametrize(
    "turns, verified",
    [
        pytest.param(
            [
                "a:沙盒环境无网络，无法用 curl 下载这个 PDF。",
                "u:你把 OSS 链接下载下来，放到沙盒里面然后交付给我。",
                "a:下载成功了，已验证 PDF 文件完整并完成交付。",
                "u:那为什么之前一直失败？",
                "a:之前工具选型错误；正确做法是用 curl 下载后再校验。",
            ],
            True,
            id="user_changed_the_method",
        ),
        pytest.param(
            [
                "a:已按订单总额直接汇总，本月收入为 120 万元。",
                "u:不对，应该先扣除退款订单再汇总，否则和财务口径对不上。",
                "a:已先扣除退款订单并重新汇总，结果验证成功，与财务数据一致。",
            ],
            True,
            id="user_corrected_a_confident_answer",
        ),
        pytest.param(
            ["a:服务暂时不可用，本次请求失败。", "u:再试一次", "a:重试成功。"],
            False,
            id="bare_retry",
        ),
        pytest.param(
            ["u:帮我下载文件", "a:下载成功。以后我认为都应该用 curl。"],
            False,
            id="self_declared_lesson",
        ),
        pytest.param(
            [
                "a:这里是第一版分析结果。",
                "u:你可以再用另一种方法分析一次。",
                "a:第二种分析也已完成。",
            ],
            False,
            id="new_request_without_failure",
        ),
    ],
)
def test_only_a_user_led_fix_counts_as_a_verified_correction(turns, verified):
    roles = {"a": "assistant", "u": "user"}
    messages = [{"role": roles[t[0]], "content": t[2:]} for t in turns]
    assert is_verified_correction(messages) is verified


def test_recent_message_repository_honors_boundary_limit_and_visible_roles(db_session):
    db_session.add(UserShadow(user_id="trajectory-user", username="Trajectory User"))
    db_session.add(
        ChatSession(chat_id="trajectory-chat", user_id="trajectory-user", title="trajectory")
    )
    base = datetime(2026, 8, 10, 12, 0, 0)
    rows = [
        ChatMessage(
            message_id=mid,
            chat_id="trajectory-chat",
            role=role,
            content=mid,
            created_at=base + timedelta(seconds=i),
        )
        for i, (mid, role) in enumerate(
            [
                ("m1", "user"),
                ("m2", "assistant"),
                ("checkpoint", "system"),
                ("m3", "user"),
                ("m4", "assistant"),
            ]
        )
    ]
    db_session.add_all(rows)
    db_session.commit()
    recent = ChatMessageRepository(db_session).list_recent_by_chat(
        "trajectory-chat", limit=2, before_seq=rows[3].chat_seq
    )
    assert [row.message_id for row in recent] == ["m2", "m3"]
