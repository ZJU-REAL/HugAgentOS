"""Local folder grants + danger-command policy store, under a temporary HUGAGENT_HOME."""

from __future__ import annotations

import importlib
import os

import pytest


def _fresh_service(tmp_path, monkeypatch):
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path))
    import features.desktop.local.grants as svc

    return importlib.reload(svc)


def test_add_list_remove_grant(tmp_path, monkeypatch):
    svc = _fresh_service(tmp_path, monkeypatch)
    assert svc.list_grants() == []
    svc.add_grant("~/proj", "read")
    svc.add_grant("~/proj", "readwrite")
    svc = _fresh_service(tmp_path, monkeypatch)  # reload: reads the same file
    items = svc.list_grants()
    assert len(items) == 1
    expected = os.path.realpath(os.path.abspath(os.path.expanduser("~/proj")))
    assert items[0]["path"] == expected
    assert items[0]["mode"] == "readwrite"
    assert [grant.path for grant in svc.grants_for_gate()] == [expected]
    svc.remove_grant("~/proj")
    assert svc.list_grants() == []


def test_invalid_mode_rejected(tmp_path, monkeypatch):
    svc = _fresh_service(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        svc.add_grant("/data/a", "sudo")


def test_policy_roundtrip_and_validation(tmp_path, monkeypatch):
    svc = _fresh_service(tmp_path, monkeypatch)
    saved = svc.set_policy({"delete": "block", "out_of_scope": "allow", "bogus": "x"})
    assert saved == {"delete": "block", "out_of_scope": "allow"}  # unknown key dropped
    assert svc.get_policy()["delete"] == "block"
    with pytest.raises(ValueError):
        svc.set_policy({"network": "nuke"})


def test_chat_permission_preset_drives_the_local_policy(tmp_path, monkeypatch):
    """桌面端不再另存权限档：本机策略直接由聊天界面那一档翻译而来。"""
    svc = _fresh_service(tmp_path, monkeypatch)
    svc.set_policy({"delete": "block"})
    # 逐项确认 / 替我批准 → 走用户配置的分类处置
    for mode in ("ask", "auto"):
        pol = svc.policy_for_gate(mode)
        assert pol.out_of_scope == "confirm"
        assert pol.workspace_write == "allow"
        assert pol.disposition_for("delete") == "block"
        assert pol.disposition_for("privilege") == "block"  # built-in default
    # 完全放开 → 全部放行
    pol = svc.policy_for_gate("full")
    assert pol.out_of_scope == "allow"
    assert pol.workspace_write == "allow"
    assert pol.disposition_for("privilege") == "allow"
