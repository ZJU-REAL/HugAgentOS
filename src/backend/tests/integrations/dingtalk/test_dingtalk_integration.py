"""DingTalk (dingtalk / dws) integration unit tests: parsing, PAT detection, repo, settings, mounts, plugin."""

import json
from dataclasses import replace

import core.config.settings as runtime_settings
import integrations.dingtalk.service as ds
import pytest
from core.capabilities.catalog.resolver import _owned_enabled_ids
from core.db.models import AdminMcpServer, AdminSkill
from integrations.dingtalk.mounts import mounts as _make_dws_creds_volumes
from integrations.dingtalk.parsing import (
    make_qr_data_uri,
    parse_auth_status,
    parse_device_login_output,
    parse_get_self,
)
from integrations.dingtalk.repository import DingTalkConnectionRepository
from integrations.dingtalk.service import DingTalkService
from tests.integrations.conftest import assert_plugin_installable
from tests.sandbox.provider_test_support import patch_open_settings

try:
    from core.llm.tools.sandbox_tool import _detect_dws_pat_authorization

    _HAS_SANDBOX_TOOL = True
except ModuleNotFoundError:
    _HAS_SANDBOX_TOOL = False


def _private_skill(skill_id: str, name: str, display_name: str, *, owner="u1", enabled=True):
    return AdminSkill(
        skill_id=skill_id,
        skill_content=f"---\nname: {name}\ndescription: d\n---",
        display_name=display_name,
        description="d",
        owner_user_id=owner,
        is_enabled=enabled,
    )


def test_parse_device_login_box():
    t = (
        "请在浏览器中打开以下链接，并输入授权码：\n"
        "  链接: https://login.dingtalk.com/oauth/device\n"
        "  授权码: WXYZ-1234\n"
        "或者直接打开以下链接：\n"
        "  https://login.dingtalk.com/oauth/device?user_code=WXYZ-1234\n"
        "授权码将在 600 秒后过期。"
    )
    assert parse_device_login_output(t) == (
        "https://login.dingtalk.com/oauth/device",
        "WXYZ-1234",
        "https://login.dingtalk.com/oauth/device?user_code=WXYZ-1234",
    )


def test_parse_device_login_json():
    t = '{"verificationUri":"https://oapi.dingtalk.com/c","userCode":"7Q2K9F","verificationUriComplete":"https://oapi.dingtalk.com/c?user_code=7Q2K9F"}'
    assert parse_device_login_output(t) == (
        "https://oapi.dingtalk.com/c",
        "7Q2K9F",
        "https://oapi.dingtalk.com/c?user_code=7Q2K9F",
    )


def test_parse_device_login_empty():
    assert parse_device_login_output("") == (None, None, None)
    assert parse_device_login_output("无链接无码") == (None, None, None)


@pytest.mark.parametrize(
    "blob,expect",
    [
        ('{"success":true,"authenticated":true}', True),
        ('{"authenticated":false,"message":"未登录"}', False),
        ("not json at all", False),
        ("", False),
        ("[1,2,3]", False),
    ],
)
def test_parse_auth_status(blob, expect):
    assert parse_auth_status(blob) is expect


def test_parse_get_self_nested():
    blob = json.dumps({"result": [{"orgEmployeeModel": {"orgUserName": "张三", "userId": "u12345", "corpId": "ding9988"}}]})
    assert parse_get_self(blob) == {"dingtalk_user_id": "u12345", "dingtalk_name": "张三", "corp_id": "ding9988"}


def test_parse_get_self_garbage():
    assert parse_get_self("oops") == {"dingtalk_user_id": None, "dingtalk_name": None, "corp_id": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "out,rc,expect",
    [
        (json.dumps({"result": [{"orgEmployeeModel": {"orgUserName": "张三", "userId": "u1"}}]}), 0, "valid"),
        (json.dumps({"error": {"category": "auth", "reason": "not_authenticated", "message": "未登录，请先执行 dws auth login"}}), 1, "invalid"),
        (json.dumps({"error": {"reason": "token_expired"}}), 1, "invalid"),
        (json.dumps({"error": {"category": "rate_limit", "reason": "too_many_requests"}}), 1, "unknown"),
        ("not json", 0, "unknown"),
        ("", 124, "unknown"),
    ],
)
async def test_verify_and_refresh_verdict(monkeypatch, out, rc, expect):
    async def fake_run_dws(user_id, args, timeout=40):
        return out, "", rc

    monkeypatch.setattr(ds, "_run_dws", fake_run_dws)
    assert await ds.verify_and_refresh("u1") == expect


def test_mark_login_expired_sets_disconnected(monkeypatch):
    captured = {}
    monkeypatch.setattr(ds, "_update_connection", lambda user_id, data: captured.update(user_id=user_id, data=data))
    ds.mark_login_expired("u1")
    assert captured["user_id"] == "u1"
    assert captured["data"]["status"] == "disconnected" and captured["data"]["last_error"] == ds._EXPIRED_ERROR


@pytest.mark.skipif(not _HAS_SANDBOX_TOOL, reason="agentscope 未安装（仅容器内测）")
def test_detect_pat_from_stderr():
    pat = _detect_dws_pat_authorization(4, "", "权限不足\nPAT_AUTHORIZATION_URL=https://open-dev.dingtalk.com/auth?x=1&userCode=ABC\n")
    assert pat is not None and pat["authorization_url"] == "https://open-dev.dingtalk.com/auth?x=1&userCode=ABC"
    assert pat["reason"] == "dingtalk_pat_consent_required"


@pytest.mark.skipif(not _HAS_SANDBOX_TOOL, reason="agentscope 未安装（仅容器内测）")
def test_detect_pat_none_when_absent():
    assert _detect_dws_pat_authorization(0, "ok", "") is None
    assert _detect_dws_pat_authorization(1, "err", "some other failure") is None


def test_settings_dws_arch_flag():
    assert runtime_settings.settings.sandbox.dws_creds_bind_mount_enabled is True


def test_dingtalk_seeded_in_system_configs():
    from core.config.constants import SEED_CONFIGS

    by_key = {row[0]: row for row in SEED_CONFIGS}
    assert {"dingtalk.client_id", "dingtalk.client_secret", "dingtalk.trusted_domains"} <= set(by_key)
    assert by_key["dingtalk.client_id"][5] is True and by_key["dingtalk.client_secret"][5] is True


def test_creds_volume_degrades_without_host_storage(monkeypatch):
    patch_open_settings(
        monkeypatch,
        replace(runtime_settings.settings, sandbox=replace(runtime_settings.settings.sandbox, opensandbox_host_storage_path="")),
    )
    assert _make_dws_creds_volumes("u1") == []


def test_creds_volume_rejects_bad_user_id():
    assert _make_dws_creds_volumes("") == [] and _make_dws_creds_volumes("../etc/passwd") == []


def test_dws_cache_dir_path():
    from integrations.dingtalk.storage import dws_cache_dir

    p = dws_cache_dir("u_abc")
    assert p.name == "u_abc" and p.parent.name == "dws_cache"


def test_connection_repo_ensure_and_update(db):
    repo = DingTalkConnectionRepository(db)
    assert repo.ensure("u1").status == "disconnected" and repo.ensure("u1").user_id == "u1"
    repo.update("u1", {"status": "pending", "login_user_code": "Z9", "granted_scopes": ["a", "b"]})
    rec2 = repo.get("u1")
    assert rec2.status == "pending" and rec2.login_user_code == "Z9" and rec2.granted_scopes == ["a", "b"]


@pytest.mark.asyncio
async def test_connection_status_dict(db):
    data = await DingTalkService().get_status("u1")
    assert data["status"] == "disconnected" and data["granted_scopes"] == []
    assert "verification_url" in data and "verification_url_complete" in data and data["qr_data_uri"] is None


@pytest.mark.asyncio
async def test_status_dict_renders_qr_when_pending(db):
    if make_qr_data_uri("https://x") is None:
        pytest.skip("segno 未安装（仅容器内测）")
    repo = DingTalkConnectionRepository(db)
    repo.ensure("u1")
    repo.update("u1", {
        "status": "pending",
        "login_verification_url_complete": "https://login.dingtalk.com/d?user_code=AB-12",
        "login_user_code": "AB-12",
    })
    data = await DingTalkService().get_status("u1")
    assert data["status"] == "pending" and (data["qr_data_uri"] or "").startswith("data:image/svg+xml")


def test_owned_private_skills_resolve_into_enabled(db):
    db.add_all([
        _private_skill("dingtalk-abc", "x", "钉钉", owner="u1", enabled=True),
        _private_skill("disabled-skill", "y", "禁用", owner="u1", enabled=False),
        _private_skill("other-user-skill", "z", "他人", owner="u2", enabled=True),
        AdminMcpServer(server_id="my-mcp", display_name="MyMCP", owner_user_id="u1", is_enabled=True),
    ])
    db.commit()
    skills, mcps = _owned_enabled_ids(db, "u1", {})
    assert "dingtalk-abc" in skills and "disabled-skill" not in skills and "other-user-skill" not in skills and "my-mcp" in mcps


def test_owned_override_disables(db):
    db.add(_private_skill("dingtalk-abc", "x", "钉钉"))
    db.commit()
    skills, _ = _owned_enabled_ids(db, "u1", {"skills": [{"id": "dingtalk-abc", "enabled": False}]})
    assert "dingtalk-abc" not in skills


def test_skill_instruction_template_has_loop():
    from core.llm.factory.defaults import _SKILL_INSTRUCTION_TEMPLATE as text

    assert "{% for skill in skills %}" in text and "{{ skill.name }}" in text


def test_dingtalk_plugin_installable(db):
    skill = assert_plugin_installable(db, "dingtalk", connection="dingtalk", skills_count=1)
    assert "钉钉" in (skill.description or "")
    assert len({k: v for k, v in (skill.extra_files or {}).items() if k != "secrets.json"}) > 50
