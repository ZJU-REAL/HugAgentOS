"""Email (email / himalaya) integration unit tests."""

import base64
from types import SimpleNamespace

import integrations.email.mounts as integrations_email_mounts
import integrations.email.service as es
import integrations.email.storage as integrations_email_storage
import pytest
from core.auth.backend import UserContext
from integrations.email.repository import EmailConnectionRepository
from integrations.email.service import EmailService, detect_provider, render_config_toml
from integrations.email.storage import email_cache_dir, email_himalaya_config
from tests.http_support import app_client
from tests.integrations.conftest import assert_plugin_installable
from tests.sandbox.provider_test_support import patch_open_settings


def _redirect_storage(monkeypatch, tmp_path):
    cache = lambda uid: tmp_path / "email_cache" / uid
    monkeypatch.setattr(integrations_email_storage, "email_cache_dir", cache)
    monkeypatch.setattr(integrations_email_storage, "email_home_dir", lambda uid: cache(uid) / "home")
    monkeypatch.setattr(
        integrations_email_storage,
        "email_himalaya_config",
        lambda uid: cache(uid) / "home" / ".config" / "himalaya" / "config.toml",
    )


def _stub_verify(monkeypatch, tmp_path, result=(True, "")):
    async def fake_verify(user_id):
        return result

    monkeypatch.setattr(es, "_verify", fake_verify)
    _redirect_storage(monkeypatch, tmp_path)


def test_detect_provider_known():
    g = detect_provider("Alice@Gmail.com")
    assert g["provider"] == "gmail" and g["imap_host"] == "imap.gmail.com" and g["imap_port"] == 993 and g["smtp_host"] == "smtp.gmail.com"
    o = detect_provider("bob@outlook.com")
    assert o["provider"] == "outlook" and o["smtp_security"] == "starttls"
    assert detect_provider("x@exmail.qq.com")["provider"] == "exmail"


def test_detect_provider_unknown():
    assert detect_provider("user@self-hosted.example") is None
    assert detect_provider("notanemail") is None and detect_provider("") is None


def test_render_config_keys_and_starttls_mapping():
    toml = render_config_toml(
        email_address="a@b.com", display_name="A", app_password="pw",
        imap_host="imap.b.com", imap_port=993, imap_security="tls",
        smtp_host="smtp.b.com", smtp_port=587, smtp_security="starttls",
    )
    for snippet in (
        "[accounts.default]", 'email = "a@b.com"', 'display-name = "A"',
        'backend.type = "imap"', 'backend.encryption.type = "tls"', "backend.port = 993",
        'backend.auth.raw = "pw"', 'message.send.backend.type = "smtp"',
        "message.send.backend.port = 587", 'message.send.backend.encryption.type = "start-tls"',
    ):
        assert snippet in toml


def test_render_config_escapes_special_chars():
    toml = render_config_toml(
        email_address="a@b.com", display_name=None, app_password='p"w\\x',
        imap_host="h", imap_port=993, imap_security="none",
        smtp_host="h", smtp_port=465, smtp_security="tls",
    )
    assert 'backend.auth.raw = "p\\"w\\\\x"' in toml
    assert 'display-name = "a@b.com"' in toml and 'backend.encryption.type = "none"' in toml


def test_crypto_round_trip():
    from core.infra.crypto import decrypt_secret, encrypt_secret

    tok = encrypt_secret("s3cr3t-app-pw")
    assert tok and tok != "s3cr3t-app-pw" and decrypt_secret(tok) == "s3cr3t-app-pw"
    assert decrypt_secret(None) is None and decrypt_secret("not-a-valid-token") is None


def test_repo_ensure_and_update(db):
    repo = EmailConnectionRepository(db)
    assert repo.ensure("u1").status == "disconnected" and repo.ensure("u1").user_id == "u1"
    repo.update("u1", {"status": "connected", "email_address": "a@b.com", "imap_port": 993})
    rec2 = repo.get("u1")
    assert rec2.status == "connected" and rec2.email_address == "a@b.com" and rec2.imap_port == 993


@pytest.mark.asyncio
async def test_status_dict_shape(db):
    data = await EmailService().get_status("u1")
    assert data["status"] == "disconnected"
    assert {"email_address", "provider", "imap_host", "smtp_host", "last_error"} <= set(data)
    assert "qr_data_uri" not in data and "verification_url" not in data


@pytest.mark.asyncio
async def test_connect_success(monkeypatch, db, tmp_path):
    _stub_verify(monkeypatch, tmp_path)
    data = await EmailService().connect("u1", email_address="alice@gmail.com", secret="app-pw", display_name="Alice")
    assert data["status"] == "connected" and data["provider"] == "gmail" and data["imap_host"] == "imap.gmail.com" and data["last_error"] is None
    rec = EmailConnectionRepository(db).get("u1")
    assert rec.secret_enc and rec.secret_enc != "app-pw" and rec.config_bundle
    assert 'backend.auth.raw = "app-pw"' in base64.b64decode(rec.config_bundle).decode("utf-8")
    assert email_himalaya_config("u1").exists()


@pytest.mark.asyncio
async def test_connect_custom_needs_server(monkeypatch, db, tmp_path):
    _redirect_storage(monkeypatch, tmp_path)
    data = await EmailService().connect("u1", email_address="user@self-hosted.example", secret="pw")
    assert data["status"] == "error" and "服务器" in (data["last_error"] or "")


@pytest.mark.asyncio
async def test_connect_verify_failure_purges(monkeypatch, db, tmp_path):
    _stub_verify(monkeypatch, tmp_path, (False, "AUTHENTICATIONFAILED"))
    data = await EmailService().connect("u1", email_address="alice@gmail.com", secret="wrong")
    assert data["status"] == "error" and "AUTHENTICATIONFAILED" in (data["last_error"] or "")
    rec = EmailConnectionRepository(db).get("u1")
    assert rec.secret_enc is None and rec.config_bundle is None and not email_himalaya_config("u1").exists()


@pytest.mark.asyncio
async def test_connect_validates_input(db):
    svc = EmailService()
    assert (await svc.connect("u1", email_address="bad", secret="x"))["status"] == "error"
    assert (await svc.connect("u1", email_address="a@b.com", secret=""))["status"] == "error"


@pytest.mark.asyncio
async def test_disconnect_clears(monkeypatch, db, tmp_path):
    _stub_verify(monkeypatch, tmp_path)
    svc = EmailService()
    await svc.connect("u1", email_address="alice@gmail.com", secret="app-pw")
    data = await svc.disconnect("u1")
    assert data["status"] == "disconnected" and data["email_address"] is None
    rec = EmailConnectionRepository(db).get("u1")
    assert rec.secret_enc is None and rec.config_bundle is None and not email_himalaya_config("u1").exists()


@pytest.mark.asyncio
async def test_config_bundle_export(monkeypatch, db, tmp_path):
    _stub_verify(monkeypatch, tmp_path)
    await EmailService().connect("u1", email_address="alice@gmail.com", secret="app-pw")
    rec = EmailConnectionRepository(db).get("u1")
    assert "[accounts.default]" in base64.b64decode(rec.config_bundle).decode("utf-8")


def test_creds_volume_degrades_without_host_storage(monkeypatch):
    patch_open_settings(
        monkeypatch,
        SimpleNamespace(sandbox=SimpleNamespace(email_creds_bind_mount_enabled=True, opensandbox_host_storage_path="")),
    )
    assert integrations_email_mounts.mounts("u1") == []


def test_creds_volume_rejects_bad_user_id():
    assert integrations_email_mounts.mounts("") == [] and integrations_email_mounts.mounts("../etc/passwd") == []


def test_email_cache_dir_path():
    p = email_cache_dir("u_abc")
    cfg = email_himalaya_config("u_abc")
    assert p.name == "u_abc" and p.parent.name == "email_cache" and cfg.name == "config.toml" and "himalaya" in str(cfg)


def test_settings_email_arch_flag():
    from core.config.settings import settings

    assert settings.sandbox.email_creds_bind_mount_enabled is True


def test_email_plugin_installable(db):
    assert_plugin_installable(db, "email", connection="email")


def test_email_routes_e2e(monkeypatch, db, tmp_path):
    from api.app import app

    _stub_verify(monkeypatch, tmp_path)
    user = UserContext(user_id="u1", user_center_id="c1", username="alice", email="a@e.com")
    with app_client(app, db_session=db, user=user, monkeypatch=monkeypatch) as client:
        r = client.get("/v1/integrations/email/status")
        assert r.status_code == 200 and r.json()["data"]["status"] == "disconnected"
        r = client.post("/v1/integrations/email/connect", json={"email_address": "alice@gmail.com", "secret": "app-pw", "display_name": "Alice"})
        assert r.status_code == 200, r.text
        assert r.json()["data"]["status"] == "connected"
        r = client.post("/v1/integrations/email/disconnect")
        assert r.status_code == 200 and r.json()["data"]["status"] == "disconnected"
