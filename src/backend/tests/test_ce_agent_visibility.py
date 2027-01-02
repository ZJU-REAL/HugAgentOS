"""CE sub-agent visibility regression tests."""

from pathlib import Path

import pytest
from core.foundation.db.edition import ce_create_all
from core.foundation.db.models import UserAgent, UserShadow
from core.capabilities.agents.edition import UserAgentService
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

# The FULL tree resolves the edition seams to edition_ee; only the derived CE tree lacks it.
_IS_CE_TREE = not (Path(__file__).resolve().parents[1] / "edition_ee").exists()


def test_ce_schema_has_no_team_membership_table():
    engine = create_engine("sqlite:///:memory:")
    ce_create_all(engine)
    assert inspect(engine).has_table("team_members") is False
    engine.dispose()


@pytest.mark.skipif(
    not _IS_CE_TREE, reason="the FULL tree lists agents through the organization repository"
)
def test_ce_list_for_user_has_no_organization_repository_contracts():
    """A fresh CE database and repository expose only personal/admin agents."""
    from core.foundation.db.edition import UserAgentRepository

    engine = create_engine("sqlite:///:memory:")
    ce_create_all(engine)
    assert inspect(engine).has_table("team_members") is False
    assert not hasattr(UserAgentRepository, "count_team_agents")
    assert not hasattr(UserAgentRepository, "list_for_team")

    session = sessionmaker(bind=engine)()
    try:
        session.add(UserShadow(user_id="ce-user", username="CE User", extra_data={}))
        session.add(UserShadow(user_id="other-user", username="Other User", extra_data={}))
        for agent_id, owner_type, user_id, enabled in (
            ("admin-enabled", "admin", None, True),
            ("admin-disabled", "admin", None, False),
            ("ce-personal", "user", "ce-user", True),
            ("other-personal", "user", "other-user", True),
        ):
            session.add(
                UserAgent(
                    agent_id=agent_id,
                    owner_type=owner_type,
                    user_id=user_id,
                    name=agent_id,
                    system_prompt="prompt",
                    is_enabled=enabled,
                )
            )
        session.commit()
        agents = UserAgentService(session).list_for_user("ce-user")

        assert {item["agent_id"] for item in agents} == {"admin-enabled", "ce-personal"}
    finally:
        session.close()
        engine.dispose()
