"""``can_add_agent`` guards both self-built agents and marketplace installs."""

import importlib

import pytest

from core.foundation.db.models import UserShadow
from core.foundation.infra.exceptions import AccessDeniedError


@pytest.mark.parametrize(("module", "name"),
    [
        ("api.personal_agents", "require_can_add_agent"),
        ("features.marketplace.api.agent_marketplace", "_require_can_add_agent"),
    ],
)
def test_agent_creation_and_marketplace_install_need_the_capability(db_session, module, name):
    require = getattr(importlib.import_module(module), name)
    db_session.add_all(
        [
            UserShadow(user_id="u_off", username="u_off", extra_data={}),
            UserShadow(user_id="u_on", username="u_on", extra_data={"can_add_agent": True}),
        ]
    )
    db_session.commit()
    with pytest.raises(AccessDeniedError):
        require("u_off", db_session)
    require("u_on", db_session)
