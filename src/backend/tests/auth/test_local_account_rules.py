"""Local accounts: one per login name, no database text in messages, metadata merged by key."""

import io

import pytest
from core.foundation.auth.accounts.local_users import LocalUserService, NewAccount
from core.foundation.db.models import LocalUser, UserShadow
from core.foundation.db.repository import LocalUserRepository
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

PASSWORD = "first-pass-123"


def _behind_our_back(db, user_id, **keys):
    """Another request changes these keys after this session has loaded the user."""
    import json

    for key, value in keys.items():
        if db.get_bind().dialect.name == "postgresql":
            sql = "UPDATE users_shadow SET metadata = metadata || jsonb_build_object(CAST(:k AS text), CAST(:v AS jsonb)) WHERE user_id = :u"
        else:
            sql = "UPDATE users_shadow SET metadata = json_set(metadata, '$.' || :k, json(:v)) WHERE user_id = :u"
        db.execute(text(sql), {"k": key, "v": json.dumps(value), "u": user_id})


def test_two_requests_for_one_name_make_one_account(db_session, monkeypatch):
    service = LocalUserService(db_session)
    real = LocalUserService._refusal

    def checked_before_the_other_commits(self, account, **rules):
        verdict = real(self, account, **rules)
        with Session(db_session.get_bind()) as other:
            if other.query(UserShadow).filter_by(username="zhangsan").first() is None:
                other.add(UserShadow(user_id="first", user_center_id="first", username="zhangsan"))
                other.commit()
        return verdict

    monkeypatch.setattr(LocalUserService, "_refusal", checked_before_the_other_commits)
    result = service.create_by_admin(NewAccount("zhangsan", PASSWORD))
    assert (result.ok, result.message) == (False, "账号已被占用")
    assert db_session.query(UserShadow).filter_by(username="zhangsan").count() == 1


def test_sso_names_may_repeat_and_the_local_account_still_signs_in(db_session):
    for center in ("sso-1", "sso-2"):
        db_session.add(UserShadow(user_id="u-" + center, user_center_id=center, username="lisi"))
        db_session.flush()
        db_session.add(LocalUser(user_id="u-" + center, password_hash="x"))
    db_session.add(UserShadow(user_id="local", user_center_id="local", username="lisi"))
    db_session.flush()
    db_session.add(LocalUser(user_id="local", password_hash="x"))
    db_session.commit()
    assert LocalUserRepository(db_session).get_by_username("lisi")[0].user_id == "local"
    db_session.add(UserShadow(user_id="local2", user_center_id="local2", username="lisi"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


@pytest.mark.parametrize("field,length,label", [("phone", 33, "联系方式"), ("real_name", 65, "真实姓名")])
def test_fields_longer_than_their_column_are_named(db_session, field, length, label):
    result = LocalUserService(db_session).create_by_admin(NewAccount("wangwu", PASSWORD, **{field: "1" * length}))
    assert not result.ok and label in result.message


def test_a_database_error_does_not_reach_the_message(db_session, monkeypatch):
    def broken(self, data):
        raise RuntimeError(f"INSERT INTO local_users {data['password_hash']}")

    monkeypatch.setattr(LocalUserRepository, "create", broken)
    result = LocalUserService(db_session).create_by_admin(NewAccount("wangwu", PASSWORD))
    assert (result.ok, result.message) == (False, "创建失败，请稍后重试")
    assert db_session.query(UserShadow).count() == 0


@pytest.fixture
def account(db_session):
    return LocalUserService(db_session).create_by_admin(NewAccount("zhaoliu", PASSWORD)).user_id


def _metadata(db, user_id):
    db.expire_all()
    return db.get(UserShadow, user_id).extra_data


def test_changing_the_password_keeps_what_others_changed(db_session, account):
    shadow = db_session.get(UserShadow, account)
    shadow.extra_data = {"must_change_password": True, "can_use_api_key": True}
    db_session.commit()
    assert shadow.extra_data["can_use_api_key"]
    _behind_our_back(db_session, account, can_use_api_key=False)
    assert LocalUserService(db_session).change_password(account, PASSWORD, "second-pass-123").ok
    assert _metadata(db_session, account) == {"can_use_api_key": False}


def test_an_avatar_upload_keeps_a_permission_withdrawn_meanwhile(db_session, account, monkeypatch):
    from api.routes.v1 import users
    from fastapi import UploadFile
    from starlette.datastructures import Headers
    from tests.http_support import make_user

    deleted = []

    class Storage:
        def upload_bytes(self, data, key):
            _behind_our_back(db_session, account, can_use_api_key=False)

        def delete(self, key):
            deleted.append(key)
            raise OSError("gone already")

    monkeypatch.setattr(users, "get_storage", Storage)
    shadow = db_session.get(UserShadow, account)
    shadow.extra_data = {"can_use_api_key": True, "avatar_storage_key": "old.png"}
    db_session.commit()
    assert shadow.extra_data["can_use_api_key"]
    image = UploadFile(io.BytesIO(b"png"), filename="a.png", headers=Headers({"content-type": "image/png"}))
    users.upload_my_avatar(image, make_user(account), db_session)
    stored = _metadata(db_session, account)
    assert stored["can_use_api_key"] is False and stored["avatar_storage_key"].endswith(".png")
    assert deleted == ["old.png"]  # and a failure to delete it did not fail the upload


def test_a_failed_avatar_save_keeps_the_old_file(db_session, account, monkeypatch):
    from api.routes.v1 import users

    deleted = []
    monkeypatch.setattr(users, "_delete_old_avatar_storage", deleted.append)
    db_session.get(UserShadow, account).extra_data = {"avatar_storage_key": "old.png"}
    db_session.commit()

    def fails():
        raise RuntimeError("commit refused")

    monkeypatch.setattr(db_session, "commit", fails)
    with pytest.raises(RuntimeError):
        users._persist_avatar_url(db_session, account, None, None)
    assert deleted == []


def test_saving_preferences_keeps_other_keys(db_session, account):
    from api.routes.v1 import user_preferences as routes
    from tests.http_support import make_user

    db_session.get(UserShadow, account).extra_data = {"preferences": {"theme": "dark"}, "tool_approval_mode": "ask"}
    db_session.commit()
    routes.update_user_preferences(routes.UserPreferences(language="en"), account, make_user(account), db_session)
    assert _metadata(db_session, account) == {
        "preferences": {"theme": "dark", "language": "en"}, "tool_approval_mode": "ask",
    }
