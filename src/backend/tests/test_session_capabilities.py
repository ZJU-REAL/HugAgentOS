"""Chat-sticky direct skill and connector activation tests."""

from __future__ import annotations

from types import SimpleNamespace

import core.foundation.db.engine as dbe
import pytest
from core.agent.assembly.selection import session_capabilities
from core.foundation.db.models import ChatSession, UserShadow
from sqlalchemy import create_engine
from tests.db_support import session_factory, share_factory

USER = "sticky_user"
CHAT = "sticky_chat"


@pytest.fixture()
def sticky_env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/sticky.db")
    dbe.Base.metadata.create_all(engine)
    test_session = session_factory(engine)
    share_factory(monkeypatch, test_session)
    with test_session() as db:
        db.add(UserShadow(user_id=USER, username=USER))
        db.add(ChatSession(chat_id=CHAT, user_id=USER, title="sticky"))
        db.commit()
    return SimpleNamespace(Session=test_session)


def test_record_and_restore_direct_capabilities(sticky_env, monkeypatch):
    session_capabilities.record_session_capability_activation(
        CHAT,
        skill_ids=["skill-a", "skill-a"],
        mcp_ids=["mcp-a"],
    )
    session_capabilities.record_session_capability_activation(
        CHAT,
        skill_ids=["skill-b"],
        mcp_ids=["mcp-a", "mcp-b"],
    )
    with sticky_env.Session() as db:
        row = db.query(ChatSession).filter(ChatSession.chat_id == CHAT).first()
        assert row.extra_data["activated_skill_ids"] == ["skill-a", "skill-b"]
        assert row.extra_data["activated_mcp_ids"] == ["mcp-a", "mcp-b"]

    import core.capabilities.catalog.resolver as resolver

    def hard_gate(db, user_id, *, skill_ids=None, mcp_ids=None):
        assert user_id == USER
        return ["skill-a"], ["mcp-a"], ["skill-b"], ["mcp-b"]

    monkeypatch.setattr(resolver, "resolve_explicit_runtime_capabilities", hard_gate)
    restored = session_capabilities.resolve_session_activated_capabilities(
        user_id=USER,
        chat_id=CHAT,
    )
    assert restored.skill_ids == ["skill-a"]
    assert restored.mcp_ids == ["mcp-a"]


def test_activation_leaves_the_other_keys_of_the_chat_alone(sticky_env):
    from core.foundation.db.json_merge import merge_json
    from sqlalchemy import event

    # Another writer (plan progress, a loaded plugin) lands between the read and the write.
    engine = sticky_env.Session.kw["bind"]
    with sticky_env.Session() as db:
        merge_json(db, ChatSession.extra_data, ChatSession.chat_id == CHAT, {"plan_progress": {"steps": 2}})
        db.commit()
    statements = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    session_capabilities.record_session_capability_activation(CHAT, skill_ids=["skill-a"])
    assert any("json_set" in statement for statement in statements)
    with sticky_env.Session() as db:
        assert db.get(ChatSession, CHAT).extra_data == {
            "plan_progress": {"steps": 2}, "activated_skill_ids": ["skill-a"], "activated_mcp_ids": []}
