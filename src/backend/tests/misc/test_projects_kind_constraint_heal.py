"""Legacy DBs with kind='personal'-only CHECK self-heal to allow local projects."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from core.foundation.db.upgrades.schema_reconcile import _patch_projects_kind_constraint_sqlite


def test_legacy_constraint_is_relaxed_once_to_allow_local(tmp_path):
    # File DB so a fresh connection re-reads the amended schema, matching prod
    # (per-request connections), unlike a per-connection in-memory DB.
    engine = create_engine(f"sqlite:///{tmp_path / 'proj.db'}")
    insert = "INSERT INTO projects VALUES ('p1','x','local',0)"
    with engine.begin() as conn:
        assert _patch_projects_kind_constraint_sqlite(conn) is False  # no table yet
        conn.exec_driver_sql(
            "CREATE TABLE projects ("
            " project_id VARCHAR(64) PRIMARY KEY, name VARCHAR(120) NOT NULL,"
            " kind VARCHAR(16) NOT NULL, pinned BOOLEAN NOT NULL,"
            " CONSTRAINT ck_projects_kind_personal CHECK (kind = 'personal'))"
        )
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(insert)
        assert _patch_projects_kind_constraint_sqlite(conn) is True
    with engine.begin() as conn:
        conn.exec_driver_sql(insert)
        conn.exec_driver_sql("INSERT INTO projects VALUES ('p2','z','personal',0)")
        assert _patch_projects_kind_constraint_sqlite(conn) is False
