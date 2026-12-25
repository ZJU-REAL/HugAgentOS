"""Chat session ``extra_data`` updates merge instead of replacing mode flags."""

from core.chat.service import ChatService


def test_update_session_merges_mode_flags_into_extra_data(db_session):
    """Updating business metadata must preserve mode-identifying flags."""
    service = ChatService(db_session)
    flags = {"code_exec_chat": True, "plan_chat": True, "agent_id": "agent_demo"}
    session = service.create_session("u1", "旧标题", extra_data={"model_name": "旧模型", **flags})

    updated = service.update_session(
        session.chat_id,
        "u1",
        {"title": "新标题", "favorite": True, "extra_data": {"model_name": "新模型"}},
    )

    assert updated.title == "新标题" and updated.favorite is True
    assert updated.extra_data == {"model_name": "新模型", **flags}
