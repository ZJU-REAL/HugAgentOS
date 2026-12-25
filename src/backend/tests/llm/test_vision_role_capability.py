"""视觉桥角色只能指派多模态模型：前端按 ``requires_capability`` 收窄下拉，后端校验才是约束。"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from api.routes.v1.models import RoleAssignRequest, assign_role_endpoint
from core.models.repository import create_provider, list_role_assignments


def test_role_listing_exposes_requires_capability(db_session):
    required = {e["role_key"]: e["requires_capability"] for e in list_role_assignments(db_session)}
    assert required.pop("vision") == "supports_vision"
    assert set(required.values()) == {None}, "加约束不能顺手把别的角色也卡住"


@pytest.mark.parametrize(
    "role,extra,allowed",
    [
        ("vision", {"supports_vision": True}, True),
        ("vision", {"supports_vision": False}, False),
        ("vision", {"supports_reasoning_effort": True}, False),
        ("vision", None, False),
        ("main_agent", {}, True),
    ],
)
def test_assigning_a_role_checks_the_model_capability(db_session, role, extra, allowed):
    provider = create_provider(
        db_session,
        display_name="某模型",
        provider_type="chat",
        base_url="http://up.test/v1",
        api_key="k",
        model_name="m",
        extra_config=extra,
    )
    body = RoleAssignRequest(provider_id=provider.provider_id)
    if allowed:
        assign_role_endpoint(role, body, None, db_session)
    else:
        with pytest.raises(HTTPException) as refused:
            assign_role_endpoint(role, body, None, db_session)
        assert refused.value.status_code == 400
    assigned = {e["role_key"]: e["provider_id"] for e in list_role_assignments(db_session)}
    assert assigned[role] == (provider.provider_id if allowed else None)
