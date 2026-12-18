"""Self-service password change: who may change it and what /v1/me reports."""
from types import SimpleNamespace

from core.auth import local_user_policy, local_users


def _configure(monkeypatch):
    settings = SimpleNamespace(edition=SimpleNamespace(edition="ee"), auth=SimpleNamespace(password_min_length=8))
    for module in (local_user_policy, local_users):
        monkeypatch.setattr(module, "settings", settings)


def test_admin_created_local_account_changes_its_own_password(db_session, monkeypatch):
    _configure(monkeypatch)
    service = local_users.LocalUserService(db_session)
    created = service.create_by_admin("pwd_user", "first-pass-123")
    assert created.ok, created.message

    assert service.change_password(created.user_id, "wrong-pass-123", "second-pass-123").message == "原密码错误"
    assert service.change_password(created.user_id, "first-pass-123", "first-pass-123").message == "新密码不能与原密码相同"
    assert service.change_password(created.user_id, "first-pass-123", "short").ok is False

    result = service.change_password(created.user_id, "first-pass-123", "second-pass-123")
    assert result.ok, result.message
    assert service.authenticate("pwd_user", "second-pass-123").ok
    assert not service.authenticate("pwd_user", "first-pass-123").ok


def test_oa_provisioned_account_cannot_change_its_random_password(db_session, monkeypatch):
    from core.db.models import LocalUser
    from core.auth.password import hash_password

    _configure(monkeypatch)
    service = local_users.LocalUserService(db_session)
    shadow, created = service.get_or_create_external_account(external_id="oa-10001", source="oa_sso")
    db_session.commit()
    assert created
    # Even someone who learns the row's secret must use the identity provider instead.
    local = db_session.query(LocalUser).filter_by(user_id=shadow.user_id).one()
    local.password_hash = hash_password("known-pass-123")
    db_session.commit()

    result = service.change_password(shadow.user_id, "known-pass-123", "second-pass-123")
    assert result.ok is False
    assert "统一" in result.message


def test_own_password_policy_by_auth_source():
    assert local_user_policy.signs_in_with_own_password({"auth_source": "local"})
    assert local_user_policy.signs_in_with_own_password({})
    assert local_user_policy.signs_in_with_own_password(None)
    assert not local_user_policy.signs_in_with_own_password({"auth_source": "oa_sso"})
    assert not local_user_policy.signs_in_with_own_password({"auth_source": "desktop_bridge"})
