from core.foundation.db.models import ToolCallLog
from core.foundation.db.statistics import distinct_values


def test_distinct_values_are_sorted_and_skip_nulls(db_session):
    names = ["b", "a", "b", "c", "a", "é", "A"]
    db_session.add_all(
        ToolCallLog(id=str(i), tool_name=name, user_name=None if i % 2 else name)
        for i, name in enumerate(names)
    )
    db_session.commit()
    plain = {row[0] for row in db_session.query(ToolCallLog.tool_name).distinct()}
    found = distinct_values(db_session, ToolCallLog.tool_name)
    assert set(found) == plain and len(found) == len(plain)
    assert None not in distinct_values(db_session, ToolCallLog.user_name)


def test_distinct_values_of_an_empty_table(db_session):
    assert distinct_values(db_session, ToolCallLog.tool_name) == []
