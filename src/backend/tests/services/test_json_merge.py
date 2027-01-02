"""Merging single keys into a JSON document, and storing None in a JSON column."""

import os

import pytest
import sqlalchemy as sa
from core.foundation.auth.accounts.users import UserService
from core.foundation.db.engine import Base
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import UserShadow
from core.foundation.db.revisions.access_revision import read_revision
from core.workspace.files.spaces.leases import space_locks
from sqlalchemy.orm import sessionmaker
from tests.db_support import empty_all_tables, file_engine


@pytest.fixture(params=["sqlite", "postgresql"])
def sessions(request, tmp_path):
    if request.param == "sqlite":
        engine = file_engine(tmp_path / "m.db")
    else:
        url = os.getenv("TEST_POSTGRES_URL")
        if not url:
            pytest.skip("TEST_POSTGRES_URL is not set")
        engine = sa.create_engine(url)
        Base.metadata.create_all(engine)
        empty_all_tables(engine)
    yield sessionmaker(engine, autoflush=False)
    engine.dispose()


def user(sessions, metadata=None):
    with sessions() as db:
        db.add(UserShadow(user_id="u", user_center_id="u", username="u", extra_data=metadata))
        db.commit()


def stored(sessions):
    with sessions() as db:
        return db.get(UserShadow, "u").extra_data


def merge(sessions, patch, **options):
    with sessions() as db:
        found = merge_json(db, UserShadow.extra_data, UserShadow.user_id == "u", patch, **options)
        db.commit()
        return found


def test_only_the_named_keys_change(sessions):
    user(sessions, {"role": "admin", "old": 1, "nested": {"a": 1}})
    assert (
        merge(
            sessions,
            {"nested": {"b": "中'\"\\"}, "none": None, "flag": False},
            remove=["old", "absent"],
        )
        == 1
    )
    assert stored(sessions) == {
        "role": "admin",
        "nested": {"b": "中'\"\\"},
        "none": None,
        "flag": False,
    }
    assert merge(sessions, {}) == 0


@pytest.mark.parametrize("empty", ["NULL", "'null'"])
def test_a_missing_document_counts_as_empty(sessions, empty):
    user(sessions, {"x": 1})
    with sessions() as db:
        db.execute(sa.text(f"UPDATE users_shadow SET metadata = {empty}"))
        db.commit()
    merge(sessions, {"a": [1]})
    assert stored(sessions) == {"a": [1]}


def test_a_stale_reader_does_not_undo_another_requests_change(sessions):
    user(sessions, {"can_use_api_key": True})
    with sessions() as slow, sessions() as other:
        service = UserService(slow)
        assert service.repo.get_by_id("u").extra_data["can_use_api_key"] is True
        slow.expire_on_commit = False
        slow.commit()  # ends the read, keeps the loaded copy
        UserService(other).update_user_metadata("u", {"can_use_api_key": False})
        service.update_user_metadata("u", {"avatar": "a.png"})
    assert stored(sessions) == {"can_use_api_key": False, "avatar": "a.png"}


def test_disabled_agents_are_added_to_the_stored_list(sessions):
    user(sessions)
    with sessions() as first, sessions() as second:
        first.expire_on_commit = False
        first.get(UserShadow, "u")
        first.commit()
        UserService(second).set_admin_subagent_enabled("u", "b", False)
        UserService(first).set_admin_subagent_enabled("u", "a", False)
    assert stored(sessions)["disabled_admin_subagent_ids"] == ["a", "b"]


def test_a_merge_moves_the_access_revision(sessions):
    """Running agents compare it before each tool call: a revoked permission must reach them."""
    user(sessions, {"can_use_api_key": True})
    with sessions() as db:
        before = read_revision(db)
        UserService(db).update_user_metadata("u", {"can_use_api_key": False})
        assert read_revision(db) != before


def test_none_is_sql_null(sessions):
    user(sessions, {})
    with sessions() as db:
        db.get(UserShadow, "u").extra_data = None
        db.commit()
        assert db.query(UserShadow).filter(UserShadow.extra_data.is_(None)).count() == 1


def test_many_accounts_are_locked_on_one_connection(sessions):
    engine = sessions.kw["bind"]
    with space_locks([f"u{n}" for n in range(200)] + ["u1"], engine=engine):
        if engine.dialect.name == "postgresql":
            assert engine.pool.checkedout() == 1
    with space_locks(["u1"], engine=engine):
        pass
