"""Shared fixtures and plugin-install assertion helpers for integration tests."""

from __future__ import annotations

import core.foundation.db.models  # noqa: F401
import pytest
from core.foundation.db.models import AdminSkill, UserShadow
from sqlalchemy.orm import sessionmaker
from tests.db_support import memory_engine, share_factory


@pytest.fixture
def db(monkeypatch):
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT", raising=False)
    eng = memory_engine()
    sessions = sessionmaker(bind=eng)
    share_factory(monkeypatch, sessions)
    s = sessions()
    s.add(UserShadow(user_id="u1", username="alice"))
    s.commit()
    try:
        yield s
    finally:
        s.close()
        eng.dispose()


def assert_plugin_installable(
    db,
    slug: str,
    *,
    connection: str,
    skills_count: int | None = None,
    check_installed_detail: bool = True,
):
    from core.capabilities.plugins import management as ps
    from features.marketplace import plugin_market

    items = plugin_market.list_plugins(db, owner_user_id="u1")
    entry = next((it for it in items if it["slug"] == slug), None)
    assert entry is not None, f"{slug} 未出现在插件列表"
    assert entry["installed"] is False
    if skills_count is not None:
        assert entry["skills_count"] == skills_count
    assert ps.get_plugin_detail(slug).get("connection") == connection

    res = ps.install_plugin(db, slug, owner_user_id="u1")
    assert res["action"] == "installed"
    skills = db.query(AdminSkill).filter(AdminSkill.source_plugin == slug).all()
    assert len(skills) == 1
    if check_installed_detail:
        assert ps.get_installed_detail(db, res["install_id"], owner_user_id="u1").get("connection") == connection
    return skills[0]
