"""站点访问密码：凭据签发/校验 + 托管路由上的密码闸。"""

import time
from types import SimpleNamespace

import pytest
from features.sites.api import sites_serve
from features.sites.rate_limit import UNLOCK_LIMIT
from core.foundation.db.models import UserShadow
from features.sites import password as site_password
from features.sites.service import SiteService
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError
from fastapi.testclient import TestClient
from features.sites.constants import ACCESS_COOKIE_NAME
from tests.http_support import make_api_app, make_api_client, make_user

FILES = [("index.html", b"<h1>secret</h1>"), ("app.js", b"console.log(1)")]


@pytest.fixture()
def owner(db_session):
    user = UserShadow(user_id="pw_owner", username="pw_owner")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def svc(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path))
    return SiteService(db_session)


@pytest.fixture()
def client(db_session, monkeypatch):
    monkeypatch.setattr('features.sites.rate_limit.redis_configured', lambda: False)
    monkeypatch.setattr('features.sites.rate_limit.settings', SimpleNamespace(deploy=SimpleNamespace(is_local=True)))
    app = make_api_app(sites_serve.router, db_session=db_session, monkeypatch=monkeypatch)
    from features.sites import rate_limit as site_rate_limit
    site_rate_limit._rate_buckets.clear()
    site_rate_limit._unlock_buckets.clear()
    return TestClient(app)


def _site(svc, owner, **kwargs):
    return svc.publish(user_id=owner.user_id, files=FILES, title="Secret", **kwargs)


def _locked_site(svc, owner, password="open-sesame"):
    return svc.set_access_password(_site(svc, owner).site_id, owner.user_id, password)


def test_only_the_owner_sets_a_password_and_it_is_stored_hashed(svc, owner):
    site = _site(svc, owner)
    with pytest.raises(BadRequestError):
        svc.set_access_password(site.site_id, owner.user_id, "ab")
    with pytest.raises(ResourceNotFoundError):
        svc.set_access_password(site.site_id, "stranger", "open-sesame")
    assert site.access_password_hash is None

    site = svc.set_access_password(site.site_id, owner.user_id, "open-sesame")
    assert "open-sesame" not in site.access_password_hash
    assert site_password.check_access_password(site, "open-sesame")
    assert not site_password.check_access_password(site, "wrong")


def test_token_is_bound_to_site_password_and_expiry(svc, owner, monkeypatch):
    site = _locked_site(svc, owner)
    token = site_password.issue_access_token(site)
    assert site_password.verify_access_token(site, token)
    extended = f"{int(time.time()) + 10**6}.{token.split('.')[1]}"
    for invalid in ("garbage", token + "x", None, extended):
        assert not site_password.verify_access_token(site, invalid)
    later = time.time() + site_password.ACCESS_TTL_SECONDS + 1
    with monkeypatch.context() as clock:
        clock.setattr(site_password, "time", SimpleNamespace(time=lambda: later))
        assert not site_password.verify_access_token(site, token)

    # 两个站点密码相同也不能互相解锁：签名把 site_id 一起算进去了。
    other = _site(svc, owner)
    other.access_password_hash = site.access_password_hash
    assert not site_password.verify_access_token(other, token)

    rotated = svc.set_access_password(site.site_id, owner.user_id, "another-one")
    assert not site_password.verify_access_token(rotated, token)


def test_visitor_gets_the_gate_page_until_the_password_unlocks_the_site(svc, owner, client):
    site = _locked_site(svc, owner)
    page, script = f"/site/{site.slug}/", f"/site/{site.slug}/app.js"

    locked = client.get(page, headers={"accept-language": "zh-CN,zh;q=0.9"})
    assert locked.status_code == 401
    assert "需要访问密码" in locked.text
    assert f"/site/{site.slug}/__api/access" in locked.text
    assert b"secret" not in locked.content
    # 验证页自己不能被 sandbox，否则拿不到解锁 cookie
    assert "Content-Security-Policy" not in locked.headers
    english = client.get(page, headers={"accept-language": "en-US,en;q=0.9"})
    assert "Password required" in english.text
    # 图片/脚本拿到一整页 HTML 只会被丢掉，回空 401 就够。
    asset = client.get(script, headers={"sec-fetch-dest": "script"})
    assert asset.status_code == 401 and asset.content == b""

    def unlock(password):
        return client.post(f"/site/{site.slug}/__api/access", json={"password": password})

    assert unlock("nope").status_code == 401
    unlocked = unlock("open-sesame")
    assert unlocked.status_code == 200 and ACCESS_COOKIE_NAME in unlocked.cookies
    # 沙箱文档在不透明源上，子资源不再带 SameSite cookie：解锁后若仍套 sandbox，
    # 脚本样式会全部 401、页面白屏。
    opened = client.get(page)
    assert opened.status_code == 200 and "secret" in opened.text
    asset = client.get(script, headers={"sec-fetch-dest": "script"})
    assert asset.status_code == 200
    for response in (opened, asset):
        assert "Content-Security-Policy" not in response.headers

    svc.clear_access_password(site.site_id, owner.user_id)
    client.cookies.clear()
    public = client.get(page)
    assert public.status_code == 200
    assert "sandbox" in public.headers["Content-Security-Policy"]


def test_unlock_attempts_are_rate_limited(svc, owner, client):
    site = _locked_site(svc, owner)
    codes = [
        client.post(f"/site/{site.slug}/__api/access", json={"password": "nope"}).status_code
        for _ in range(UNLOCK_LIMIT + 2)
    ]
    assert codes[: UNLOCK_LIMIT] == [401] * UNLOCK_LIMIT
    assert codes[-1] == 429


def test_manager_is_handed_a_credential_so_assets_skip_the_lookup(
    svc, owner, client, monkeypatch
):
    """管理者免密进入后要拿到凭据，否则同一页的每个资源都要重查一次会话 + 权限。"""
    site = _locked_site(svc, owner)

    async def _as_owner(_request):
        return owner.user_id

    monkeypatch.setattr("api.deps._resolve_session_user_id", _as_owner)
    opened = client.get(f"/site/{site.slug}/")
    assert opened.status_code == 200
    assert "secret" in opened.text
    assert ACCESS_COOKIE_NAME in opened.cookies


def test_manager_skips_the_gate_but_visitors_do_not(svc, owner, db_session):
    db_session.add(UserShadow(user_id="pw_stranger", username="pw_stranger"))
    db_session.commit()
    site = _locked_site(svc, owner)
    assert svc.authorize_access(site, owner.user_id, None)
    assert not svc.authorize_access(site, "pw_stranger", None)
    assert not svc.authorize_access(site, None, None)
    assert svc.authorize_access(site, None, site_password.issue_access_token(site))


def test_management_endpoints_set_and_clear_the_password(svc, owner, db_session, monkeypatch):
    """站点管理面板走的就是这两个接口——顺带确认 DELETE 没被 /{site_id} 抢走路由。"""
    from features.sites.api import sites as sites_routes

    api = make_api_client(sites_routes.router, db_session=db_session, user=make_user(owner.user_id), monkeypatch=monkeypatch)
    site = _site(svc, owner)

    assert api.get(f"/v1/sites/{site.site_id}").json()["data"]["has_password"] is False

    created = api.put(f"/v1/sites/{site.site_id}/password", json={"password": "open-sesame"})
    assert created.status_code == 200
    assert created.json()["data"]["has_password"] is True
    assert "open-sesame" not in created.text

    cleared = api.delete(f"/v1/sites/{site.site_id}/password")
    assert cleared.status_code == 200
    assert cleared.json()["data"]["has_password"] is False
    # 站点本身还在，没被当成删除站点
    assert api.get(f"/v1/sites/{site.site_id}").status_code == 200
