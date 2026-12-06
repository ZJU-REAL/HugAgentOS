"""The content-management console permission folds into system configuration."""

import sqlalchemy as sa
from core.auth.capabilities import BOOL_CAPABILITY_DEFAULTS, PAGE_ADMIN_FLAGS
from core.db.data_repair import merge_permission_bit


def test_content_manage_bit_is_retired():
    assert "can_content_manage" not in BOOL_CAPABILITY_DEFAULTS
    assert PAGE_ADMIN_FLAGS == ("can_system_config",)


def test_upgrade_grants_system_config_to_content_managers_and_drops_the_bit(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'perm.db'}")
    meta = sa.MetaData()
    users = sa.Table("users_shadow", meta, sa.Column("user_id", sa.String, primary_key=True), sa.Column("metadata", sa.JSON))
    teams = sa.Table("teams", meta, sa.Column("team_id", sa.String, primary_key=True), sa.Column("default_permissions", sa.JSON))
    roles = sa.Table("roles", meta, sa.Column("role_id", sa.String, primary_key=True), sa.Column("permissions", sa.JSON))
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(users.insert(), [
            {"user_id": "content", "metadata": {"can_content_manage": True, "can_system_config": False}},
            {"user_id": "denied", "metadata": {"can_content_manage": False}},
            {"user_id": "config", "metadata": {"can_system_config": True}},
            {"user_id": "plain", "metadata": {"role": "member"}},
        ])
        conn.execute(teams.insert(), [{"team_id": "t", "default_permissions": {"can_content_manage": True}}])
        conn.execute(roles.insert(), [{"role_id": "r", "permissions": {"can_content_manage": False, "can_add_skill": True}}])

        assert merge_permission_bit(conn, "can_content_manage", "can_system_config") == 4

        by_id = dict(conn.execute(sa.select(users.c.user_id, users.c.metadata)).fetchall())
        assert by_id["content"] == {"can_system_config": True}
        assert by_id["denied"] == {}
        assert by_id["config"] == {"can_system_config": True}
        assert by_id["plain"] == {"role": "member"}
        assert conn.execute(sa.select(teams.c.default_permissions)).scalar_one() == {"can_system_config": True}
        assert conn.execute(sa.select(roles.c.permissions)).scalar_one() == {"can_add_skill": True}
