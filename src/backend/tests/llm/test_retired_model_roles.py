"""老库里残留的已下线角色（``code_exec``）指派行既不显示，也不能卡住供应商的删除与改类型。"""

from core.foundation.db.models import ModelRoleAssignment
from core.models.repository import (
    create_provider,
    list_role_assignments,
    provider_is_referenced,
)


def test_stale_retired_assignment_is_hidden_and_not_a_reference(db_session):
    provider_id = create_provider(
        db_session,
        display_name="m",
        provider_type="chat",
        base_url="http://x",
        api_key="k",
        model_name="m",
    ).provider_id
    for role in ("code_exec", "summarizer"):
        db_session.add(ModelRoleAssignment(role_key=role, provider_id=provider_id))
    db_session.commit()

    assert "code_exec" not in {r["role_key"] for r in list_role_assignments(db_session)}
    assert provider_is_referenced(db_session, provider_id) == ["summarizer"]
