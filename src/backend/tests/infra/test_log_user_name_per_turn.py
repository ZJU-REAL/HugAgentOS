"""Call-log rows of one turn look the user's display name up once, not once per row."""
import asyncio
import contextvars

from sqlalchemy.orm import sessionmaker

from core.foundation.db.models import SkillCallLog, ToolCallLog, UserShadow
from core.foundation.observability import log_context
from core.foundation.observability import log_records


def _count_lookups(monkeypatch):
    lookups = []
    real = log_context._lookup_username
    monkeypatch.setattr(log_context, "_lookup_username", lambda db, uid: lookups.append(uid) or real(db, uid))
    return lookups


def test_a_turn_resolves_the_user_name_once_for_every_log_row(db_session, monkeypatch):
    monkeypatch.setattr(log_records, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    db_session.add(UserShadow(user_id="u", username="zhangsan01"))
    db_session.commit()
    lookups = _count_lookups(monkeypatch)

    def turn():
        log_context.set_current_message_id("m1")

        async def rows():
            # Rows are written off the event loop, each in a copy of the turn's context.
            for index in range(3):
                await asyncio.to_thread(log_records.write_tool_call_sync,
                                        {"id": f"t{index}", "tool_name": "x", "user_id": "u"})
            await asyncio.to_thread(log_records.write_skill_call_sync,
                                    {"id": "s1", "skill_id": "k", "user_id": "u"})

        asyncio.run(rows())

    contextvars.copy_context().run(turn)
    assert lookups == ["u"]
    assert {row.user_name for row in db_session.query(ToolCallLog)} == {"zhangsan01"}
    assert [row.user_name for row in db_session.query(SkillCallLog)] == ["zhangsan01"]

    # The next turn looks again (a renamed user shows up from then on).
    contextvars.copy_context().run(lambda: (log_context.set_current_message_id("m2"),
                                            log_records.write_tool_call_sync(
                                                {"id": "t9", "tool_name": "x", "user_id": "u"})))
    assert lookups == ["u", "u"]


def test_rows_outside_a_turn_still_get_the_name(db_session, monkeypatch):
    monkeypatch.setattr(log_records, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    db_session.add(UserShadow(user_id="u2", username="lisi"))
    db_session.commit()
    contextvars.copy_context().run(
        lambda: log_records.write_tool_call_sync({"id": "t1", "tool_name": "x", "user_id": "u2"}))
    assert db_session.get(ToolCallLog, "t1").user_name == "lisi"


def test_sub_agent_rows_reuse_the_turn_name_through_their_run_id(db_session, monkeypatch):
    """A sub-agent runs in an empty context; its rows carry the run id instead."""
    from core.foundation.infra.logging import run_id_var

    monkeypatch.setattr(log_records, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    db_session.add(UserShadow(user_id="u3", username="wangwu"))
    db_session.commit()
    lookups = _count_lookups(monkeypatch)

    def turn():
        run_id_var.set("run-1")
        log_context.set_current_message_id("m1")
        log_records.write_tool_call_sync({"id": "p1", "tool_name": "x", "user_id": "u3", "run_id": "run-1"})
        child = contextvars.Context()
        for index in range(3):
            child.run(log_records.write_tool_call_sync,
                      {"id": f"c{index}", "tool_name": "x", "user_id": "u3", "run_id": "run-1"})
        # Another user's row in the same run never reads this user's name.
        child.run(log_records.write_tool_call_sync,
                  {"id": "o1", "tool_name": "x", "user_id": "nobody", "run_id": "run-1"})

    contextvars.copy_context().run(turn)
    assert lookups == ["u3", "nobody"]
    assert db_session.get(ToolCallLog, "c2").user_name == "wangwu"
    assert db_session.get(ToolCallLog, "o1").user_name is None
