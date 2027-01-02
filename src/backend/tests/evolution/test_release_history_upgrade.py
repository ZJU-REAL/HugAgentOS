"""``evofix01`` / ``ce_evofix01``: consent, release steps and the in-flight index on an existing database."""

import json

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from core.foundation.db.models.evolution import EvolutionEpisode, EvolutionRelease
from core.foundation.db.upgrades import release_history_upgrade


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users_shadow (user_id VARCHAR(64) PRIMARY KEY, metadata JSON)"))
        conn.execute(text(
            "CREATE TABLE evolution_episodes (episode_id VARCHAR(64) PRIMARY KEY, user_id VARCHAR(64), "
            "backfilled BOOLEAN NOT NULL, privacy_class VARCHAR(16) NOT NULL, created_at DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE evolution_releases (release_id VARCHAR(64) PRIMARY KEY, target_kind VARCHAR(16), "
            "target_asset_id VARCHAR(128), stage VARCHAR(24), created_at DATETIME, updated_at DATETIME)"
        ))
    yield engine
    engine.dispose()


def _run(engine, step):
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with context.begin_transaction():
            step(Operations(context))
        conn.commit()


def _rows(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).all()


def _insert(engine, sql, rows):
    with engine.begin() as conn:
        conn.execute(text(sql), rows)


def test_backfilled_episodes_of_users_who_did_not_agree_become_private(engine, monkeypatch):
    monkeypatch.setattr(release_history_upgrade, "_BATCH", 2)
    on = {"evolution_prefs": {"enabled": True}}
    users = {
        "agreed": on, "off": {"evolution_prefs": {"enabled": False}}, "silent": {}, "blank": None,
        "withheld": {**on, "can_use_evolution": False}, "root": {**on, "can_use_evolution": False, "role": "super_admin"},
    }
    _insert(engine, "INSERT INTO users_shadow VALUES (:u, :m)", [{"u": u, "m": json.dumps(m)} for u, m in users.items()])
    owners = [*users, "deleted", None]
    _insert(
        engine, "INSERT INTO evolution_episodes VALUES (:id, :u, :b, 'tenant', '2026-12-01')",
        [{"id": f"{u}-{b}-{i}", "u": u, "b": b} for u in owners for b in (True, False) for i in range(5)],
    )
    for _ in range(2):
        _run(engine, release_history_upgrade.upgrade)
        shared = _rows(engine, "SELECT user_id, COUNT(*) FROM evolution_episodes WHERE backfilled AND privacy_class = 'tenant' GROUP BY user_id")
        assert dict(shared) == {"agreed": 5, "root": 5}
        # What a live run recorded was decided by the user's setting at that moment.
        assert _rows(engine, "SELECT COUNT(*) FROM evolution_episodes WHERE NOT backfilled AND privacy_class = 'tenant'") == [(40,)]


def test_releases_get_their_step_times_and_one_stays_in_flight(engine):
    insert = "INSERT INTO evolution_releases (release_id, target_kind, target_asset_id, stage, created_at, updated_at) VALUES (:id, 'skill', :a, :s, :c, :u)"
    _insert(engine, insert, [
        {"id": i, "a": a, "s": s, "c": f"2026-12-0{c}", "u": f"2026-12-0{u}"}
        for i, a, s, c, u in (
            ("live", "a", "active", 1, 3), ("old", "a", "shadow", 2, 2), ("new", "a", "canary", 4, 5), ("other", "b", "shadow", 1, 1),
        )
    ])
    for _ in range(2):
        _run(engine, release_history_upgrade.upgrade)
        assert _rows(engine, "SELECT release_id, stage, stage_started_at, exposed_at FROM evolution_releases ORDER BY release_id") == [
            ("live", "active", "2026-12-03", "2026-12-01"), ("new", "canary", "2026-12-05", "2026-12-04"),
            ("old", "rejected", "2026-12-02", None), ("other", "shadow", "2026-12-01", None),
        ]
        with pytest.raises(IntegrityError):
            _insert(engine, insert, [{"id": "x", "a": "b", "s": "canary", "c": "2026-12-06", "u": "2026-12-06"}])

    schema = inspect(engine)
    for model, name in ((EvolutionRelease, "uq_evolution_releases_in_flight"), (EvolutionEpisode, "idx_evolution_episodes_shared")):
        declared = next(i for i in model.__table__.indexes if i.name == name)
        built = next(i for i in schema.get_indexes(model.__tablename__) if i["name"] == name)
        assert (built["column_names"], bool(built["unique"])) == ([c.name for c in declared.columns], declared.unique)
        assert str(built["dialect_options"]["sqlite_where"]) == str(declared.dialect_options["sqlite"]["where"])

    _run(engine, release_history_upgrade.downgrade)
    assert "exposed_at" not in {c["name"] for c in inspect(engine).get_columns("evolution_releases")}
