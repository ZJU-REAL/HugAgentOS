"""Installing from the skill / MCP marketplace is its own permission, separate from self-adding."""

import importlib

import pytest
import sqlalchemy as sa
from core.foundation.db.models import UserShadow
from core.foundation.db.upgrades.data_repair import copy_permission_bit
from core.foundation.infra.exceptions import AccessDeniedError


def _users(db_session, **metas):
    for uid, meta in metas.items():
        db_session.add(UserShadow(user_id=uid, username=uid, extra_data=meta))
    db_session.commit()


@pytest.mark.parametrize(
    "module, install, add",
    [
        ("marketplace", "market_skill", "skill"),
        ("mcp_marketplace", "market_mcp", "mcp"),
        ("agent_marketplace", "market_agent", "agent"),
    ],
)
def test_market_install_and_self_add_use_their_own_bits(db_session, module, install, add):
    api = importlib.import_module(f"features.marketplace.api.{module}")
    require_install = getattr(api, f"_require_can_install_{install}")
    require_add = getattr(api, f"_require_can_add_{add}")
    _users(db_session, market={f"can_install_{install}": True}, own={f"can_add_{add}": True})
    require_install("market", db_session)
    require_add("own", db_session)
    with pytest.raises(AccessDeniedError):
        require_install("own", db_session)
    with pytest.raises(AccessDeniedError):
        require_add("market", db_session)


def test_market_only_user_can_remove_what_they_installed(db_session):
    from api.routes.v1.me_capabilities import _require_own_or_market

    _users(db_session, r_market={"can_install_market_skill": True}, r_none={})
    _require_own_or_market("r_market", db_session, "skill")
    with pytest.raises(AccessDeniedError):
        _require_own_or_market("r_market", db_session, "mcp")
    with pytest.raises(AccessDeniedError):
        _require_own_or_market("r_none", db_session, "skill")


def test_upgrade_copies_self_add_bits_to_market_bits(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'perm.db'}")
    meta = sa.MetaData()
    users = sa.Table(
        "users_shadow",
        meta,
        sa.Column("user_id", sa.String, primary_key=True),
        sa.Column("metadata", sa.JSON),
    )
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            users.insert(),
            [
                {"user_id": "off", "metadata": {"can_add_skill": False}},
                {"user_id": "on", "metadata": {"can_add_skill": True, "can_add_mcp": True}},
            ],
        )
        assert copy_permission_bit(conn, "can_add_skill", "can_install_market_skill") == 2
        assert copy_permission_bit(conn, "can_add_mcp", "can_install_market_mcp") == 1
        by_id = dict(conn.execute(sa.select(users.c.user_id, users.c.metadata)).fetchall())
        assert by_id["off"]["can_install_market_skill"] is False
        assert (
            by_id["on"]["can_install_market_skill"] is True
            and by_id["on"]["can_install_market_mcp"] is True
        )


def test_private_chat_mode_market_installs_follow_permission_and_visibility(
    db_session, monkeypatch
):
    """A private mode installs into its owner's account, so it needs the market bit and visibility."""
    from core.chat.modes import service as modes
    from features.marketplace import edition as ml

    _users(db_session, cm_market={"can_install_market_skill": True}, cm_none={})
    installed = []

    class Catalog:
        def install_marketplace_skill(self, db, slug, owner_user_id=None):
            installed.append((slug, owner_user_id))
            return {"skill_id": f"{owner_user_id}-{slug}"}

    monkeypatch.setattr(modes, "marketplace_catalog", lambda: Catalog())
    monkeypatch.setattr(ml, "get_hidden_item_ids", lambda db, kind, uid: {"hidden"}, raising=False)
    svc = modes.ChatModeService(db_session)

    out = {"skill_ids": ["market:open", "market:hidden", "own-skill"]}
    svc._install_market_refs(out, "cm_market")
    assert out["skill_ids"] == ["cm_market-open", "own-skill"]

    out = {"skill_ids": ["market:open"]}
    svc._install_market_refs(out, "cm_none")
    assert out["skill_ids"] == []
    # Official modes (no owner) are administrator-configured and keep full access.
    out = {"skill_ids": ["market:hidden"]}
    svc._install_market_refs(out, None)
    assert out["skill_ids"] == ["None-hidden"]
    assert installed == [("open", "cm_market"), ("hidden", None)]


def test_plugin_market_install_and_zip_import_use_their_own_bits(db_session):
    from api.routes.v1.plugins import (
        _require_can_import_plugin,
        _require_can_install_market_plugin,
        _require_plugin_manage,
    )

    _users(
        db_session,
        p_market={"can_install_market_plugin": True},
        p_own={"can_import_plugin": True},
        p_none={},
    )
    _require_can_install_market_plugin("p_market", db_session)
    with pytest.raises(AccessDeniedError):
        _require_can_install_market_plugin("p_own", db_session)
    _require_can_import_plugin("p_own", db_session)
    with pytest.raises(AccessDeniedError):
        _require_can_import_plugin("p_market", db_session)
    # Accepting an upgrade of a plugin you already have: either bit is enough.
    _require_plugin_manage("p_market", db_session)
    _require_plugin_manage("p_own", db_session)
    with pytest.raises(AccessDeniedError):
        _require_plugin_manage("p_none", db_session)


def test_sqlite_second_copy_runs_on_a_database_that_ran_the_first(tmp_path):
    """A local database that already split skill / MCP still gets the plugin / agent copy once."""
    from datetime import datetime, timezone

    from core.foundation.db.upgrades.data_repair import run_data_repairs_once

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'local2.db'}")
    meta = sa.MetaData()
    users = sa.Table(
        "users_shadow",
        meta,
        sa.Column("user_id", sa.String, primary_key=True),
        sa.Column("metadata", sa.JSON),
    )
    blocks = sa.Table(
        "content_blocks",
        meta,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("payload", sa.JSON),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("updated_by", sa.String),
    )
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            blocks.insert().values(
                id="data-repair:mktperm01",
                payload={"done": True},
                updated_at=datetime.now(timezone.utc),
                updated_by="t",
            )
        )
        conn.execute(
            users.insert(),
            [
                {
                    "user_id": "u",
                    "metadata": {
                        "can_add_skill": True,
                        "can_import_plugin": True,
                        "can_add_agent": False,
                    },
                }
            ],
        )
        assert run_data_repairs_once(conn) is True
        meta_row = conn.execute(sa.select(users.c.metadata)).scalar_one()
        # mktperm01 had already run, so the skill bit is left alone.
        assert "can_install_market_skill" not in meta_row
        assert (
            meta_row["can_install_market_plugin"] is True
            and meta_row["can_install_market_agent"] is False
        )
        assert run_data_repairs_once(conn) is False


def test_market_agent_install_only_brings_bound_items_the_user_may_install(db_session, monkeypatch):
    """Installing a market agent must not install bound market plugins / skills past their own bits."""
    from features.marketplace import edition as ml
    from features.marketplace.install_permission import market_install_gate

    _users(
        db_session,
        b_agent={"can_install_market_agent": True},
        b_all={
            "can_install_market_agent": True,
            "can_install_market_plugin": True,
            "can_install_market_skill": True,
        },
    )
    reads = []
    monkeypatch.setattr(
        ml,
        "get_hidden_item_ids",
        lambda db, kind, uid: reads.append(kind) or {"hidden"},
        raising=False,
    )
    gate = market_install_gate(db_session, "b_agent")
    assert gate("plugin", "p") is False and gate("skill", "s") is False
    gate = market_install_gate(db_session, "b_all")
    assert gate("plugin", "p") is True and gate("skill", "s") is True
    assert gate("plugin", "hidden") is False
    assert len(reads) == 2  # one hidden-set read per kind, however many items are checked
    # Admin installs (no owner) are not limited.
    assert market_install_gate(db_session, None)("plugin", "hidden") is True


def test_without_build_permission_agent_edits_are_on_off_and_name_only(db_session):
    from core.capabilities.agents.service import edit_needs_build_permission

    _users(db_session, e_market={"can_install_market_agent": True}, e_build={"can_add_agent": True})
    assert edit_needs_build_permission(db_session, "e_market", {"is_enabled": False}) is False
    assert (
        edit_needs_build_permission(db_session, "e_market", {"name": "新名字", "is_enabled": True})
        is False
    )
    assert edit_needs_build_permission(db_session, "e_market", {"system_prompt": "x"}) is True
    assert (
        edit_needs_build_permission(db_session, "e_market", {"name": "n", "skill_ids": []}) is True
    )
    assert (
        edit_needs_build_permission(db_session, "e_build", {"system_prompt": "x", "skill_ids": []})
        is False
    )
