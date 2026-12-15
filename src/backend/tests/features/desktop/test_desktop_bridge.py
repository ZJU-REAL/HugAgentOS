"""混合架构 P2：桌面壳 → 本机后端身份桥接（features.desktop.auth.bridge）。

桥接语义：秘密匹配 + 用户头合法 → 按云端 user_center_id get-or-create 本机
shadow 用户并授予 CE 管理能力；任何不满足都静默 None（回落常规认证）。
"""

from __future__ import annotations
from tests.features.desktop.index_fixtures import _capability_index
from features.desktop.bridge import identity as bridge_identity

import base64
import json

from features.desktop.auth import bridge as desktop_bridge


class _Req:
    """resolve_bridge_user 只用 request.headers.get()，一个 dict 壳即可。"""

    def __init__(self, headers=None):
        self.headers = headers or {}


def _user_header(**overrides) -> str:
    payload = {"user_center_id": "cloud_user_42", "username": "aaron", **overrides}
    return base64.b64encode(json.dumps(payload).encode()).decode()


def test_disabled_without_env(db_session, monkeypatch):
    monkeypatch.delenv(desktop_bridge.BRIDGE_SECRET_ENV, raising=False)
    req = _Req({desktop_bridge.BRIDGE_SECRET_HEADER: "whatever"})
    assert desktop_bridge.resolve_bridge_user(req, db_session) is None


def test_secret_mismatch_falls_through(db_session, monkeypatch):
    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    req = _Req(
        {
            desktop_bridge.BRIDGE_SECRET_HEADER: "wrong",
            desktop_bridge.BRIDGE_USER_HEADER: _user_header(),
        }
    )
    assert desktop_bridge.resolve_bridge_user(req, db_session) is None


def test_non_ascii_secret_is_refused_not_an_error(db_session, monkeypatch):
    # Header bytes arrive latin-1 decoded; comparing such a str raises TypeError.
    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    req = _Req(
        {
            desktop_bridge.BRIDGE_SECRET_HEADER: "s3cr\u00e9t",
            desktop_bridge.BRIDGE_USER_HEADER: _user_header(),
        }
    )
    assert desktop_bridge.resolve_bridge_user(req, db_session) is None


def test_malformed_user_header_falls_through(db_session, monkeypatch):
    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    req = _Req(
        {
            desktop_bridge.BRIDGE_SECRET_HEADER: "s3cret",
            desktop_bridge.BRIDGE_USER_HEADER: "not-base64!!",
        }
    )
    assert desktop_bridge.resolve_bridge_user(req, db_session) is None


def test_bridge_seeds_cloud_user_with_admin_caps(db_session, monkeypatch):
    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    req = _Req(
        {
            desktop_bridge.BRIDGE_SECRET_HEADER: "s3cret",
            desktop_bridge.BRIDGE_USER_HEADER: _user_header(),
        }
    )
    ctx = desktop_bridge.resolve_bridge_user(req, db_session)
    assert ctx is not None
    assert ctx.user_center_id == "cloud_user_42"
    assert ctx.username == "aaron"

    from core.db.models import UserShadow

    shadow = (
        db_session.query(UserShadow)
        .filter(UserShadow.user_center_id == "cloud_user_42")
        .first()
    )
    assert shadow is not None
    meta = shadow.extra_data or {}
    # 本机实例的机器主人：管理能力已 seed，且不触发首启向导/改密。
    assert meta.get("can_system_config") is True
    assert meta.get("desktop_bridge_admin") is True
    assert meta.get("auth_source") == "desktop_bridge"
    assert "must_change_password" not in meta
    assert "onboarding_required" not in meta


def test_bridge_is_idempotent_same_identity(db_session, monkeypatch):
    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    req = _Req(
        {
            desktop_bridge.BRIDGE_SECRET_HEADER: "s3cret",
            desktop_bridge.BRIDGE_USER_HEADER: _user_header(),
        }
    )
    first = desktop_bridge.resolve_bridge_user(req, db_session)
    second = desktop_bridge.resolve_bridge_user(req, db_session)
    assert first is not None and second is not None
    assert first.user_id == second.user_id

    from core.db.models import UserShadow

    count = (
        db_session.query(UserShadow)
        .filter(UserShadow.user_center_id == "cloud_user_42")
        .count()
    )
    assert count == 1


def test_expired_cloud_authorization_preserves_shell_verified_local_identity(db_session, monkeypatch, tmp_path):
    from features.desktop.bridge import client as cloud
    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(tmp_path / "caps"))
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: None)
    monkeypatch.setattr(
        bridge_identity,
        'get_identity_state',
        lambda: {"user_center_id": "u42", "shell_user_center_id": "cloud_user_42"},
    )
    request = _Req({desktop_bridge.BRIDGE_SECRET_HEADER:"s3cret", desktop_bridge.BRIDGE_USER_HEADER:_user_header()})
    assert desktop_bridge.resolve_bridge_user(request, db_session).user_center_id == "cloud_user_42"
    monkeypatch.setattr(bridge_identity, 'get_identity_state', lambda: None)
    assert desktop_bridge.resolve_bridge_user(request, db_session) is None


def test_shell_user_center_id_mirrors_the_desktop_shell_namespace():
    from features.desktop.bridge.identity import shell_user_center_id

    assert shell_user_center_id("https://hugagent.quant-chi.com", "u-1") == "cloud:hugagent.quant-chi.com:443:u-1"
    assert shell_user_center_id("http://203.0.113.10:8012/", "u-1") == "cloud:203.0.113.10:8012:u-1"
    assert shell_user_center_id("http://127.0.0.1", "u-1") == "cloud:127.0.0.1:80:u-1"


def test_bridge_user_must_match_the_namespaced_identity(db_session, monkeypatch, tmp_path):
    """壳送来的标识带云端命名空间；本机只认与当前凭据身份推出的同一标识。"""
    from features.desktop.bridge import client as cloud

    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(tmp_path / "caps"))
    monkeypatch.setattr(bridge_identity, 'get_state', lambda: None)
    monkeypatch.setattr(
        bridge_identity,
        'get_identity_state',
        lambda: {"user_center_id": "u42", "shell_user_center_id": "cloud:hugagent.quant-chi.com:443:u42"},
    )
    namespaced = _Req({
        desktop_bridge.BRIDGE_SECRET_HEADER: "s3cret",
        desktop_bridge.BRIDGE_USER_HEADER: _user_header(user_center_id="cloud:hugagent.quant-chi.com:443:u42"),
    })
    assert desktop_bridge.resolve_bridge_user(namespaced, db_session).user_center_id == "cloud:hugagent.quant-chi.com:443:u42"
    raw = _Req({
        desktop_bridge.BRIDGE_SECRET_HEADER: "s3cret",
        desktop_bridge.BRIDGE_USER_HEADER: _user_header(user_center_id="u42"),
    })
    assert desktop_bridge.resolve_bridge_user(raw, db_session) is None


def test_unchanged_bridge_authentication_does_not_write(db_session, monkeypatch):
    from sqlalchemy import event

    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")
    req = _Req(
        {
            desktop_bridge.BRIDGE_SECRET_HEADER: "s3cret",
            desktop_bridge.BRIDGE_USER_HEADER: _user_header(),
        }
    )
    first = desktop_bridge.resolve_bridge_user(req, db_session)
    writes = []

    def record(conn, cursor, statement, params, context, many):
        if statement.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE")):
            writes.append(statement.split()[0])

    event.listen(db_session.bind, "before_cursor_execute", record)
    try:
        for _ in range(3):
            assert desktop_bridge.resolve_bridge_user(req, db_session).user_id == first.user_id
        assert writes == []
    finally:
        event.remove(db_session.bind, "before_cursor_execute", record)


def test_bridge_profile_changes_still_refresh(db_session, monkeypatch):
    monkeypatch.setenv(desktop_bridge.BRIDGE_SECRET_ENV, "s3cret")

    def req(**values):
        return _Req(
            {
                desktop_bridge.BRIDGE_SECRET_HEADER: "s3cret",
                desktop_bridge.BRIDGE_USER_HEADER: _user_header(**values),
            }
        )

    first = desktop_bridge.resolve_bridge_user(
        req(avatar_url="https://example.com/a.png"), db_session
    )
    changed = desktop_bridge.resolve_bridge_user(
        req(username="updated", email="new@example.com"), db_session
    )
    assert changed.user_id == first.user_id
    assert changed.username == "updated"
    assert changed.email == "new@example.com"
    assert changed.avatar_url == "https://example.com/a.png"
