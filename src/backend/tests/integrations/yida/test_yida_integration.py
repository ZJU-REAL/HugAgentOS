"""Shared Yida plugin, connection service, path, and SKILL.md regression tests."""

import json
import os
import time

import integrations.yida.service as ys
import pytest
from core.sandbox.processes.completion import CompletionMixin
from integrations.yida.execution import _NO_WS_MARKER
from tests.integrations.conftest import assert_plugin_installable


async def _yida_svc(tmp_path, monkeypatch):
    monkeypatch.setattr(ys, "_host_workspace_dir", lambda uid: tmp_path / uid / "workspace")
    await ys._clear_pending("u1")
    return ys.YidaService()


async def _save_pending(qr_url="https://q"):
    await ys._save_pending("u1", {"session_file": ".cache/qr.json", "qr_url": qr_url, "started_at": time.time()})


def _write_cookie(tmp_path, content='{"cookies":[]}'):
    cache = tmp_path / "u1" / "workspace" / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    cookie_file = cache / "cookies-public.json"
    cookie_file.write_text(content, encoding="utf-8")
    return cookie_file


def test_yida_extract_result_json():
    out = (
        "some sandbox noise\n"
        '{"status":"need_qr_scan","qr_url":"https://login.dingtalk.com/x",'
        '"session_file":".cache/qr-session.json","poll_command":"openyida login --agent-poll ..."}\n'
    )
    data = ys.extract_result_json(out)
    assert data and data["status"] == "need_qr_scan"
    assert ys.extract_result_json("not json at all") is None and ys.extract_result_json("") is None
    assert ys.extract_result_json('{"status":"old"}\n{"status":"ok","corp_id":"c1"}')["status"] == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize(("verdict", "expected_status"), [("valid", "connected"), ("invalid", "disconnected"), ("unknown", "connected")])
async def test_yida_probe_status_reconciles_real_login(tmp_path, monkeypatch, verdict, expected_status):
    svc = await _yida_svc(tmp_path, monkeypatch)
    cookie_file = _write_cookie(tmp_path)
    first_mtime_ns = cookie_file.stat().st_mtime_ns

    async def fake_run(user_id, command, timeout):
        assert command == ys._PROBE_COMMAND
        return json.dumps({"verdict": verdict}), 0

    monkeypatch.setattr(svc, "_run_in_sandbox", fake_run)
    assert (await svc.probe_status("u1"))["status"] == expected_status
    assert cookie_file.exists()

    meta_path = tmp_path / "u1" / "connection.json"
    if verdict == "valid":
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["status"] == "connected" and meta["last_verified_at"]
    elif verdict == "invalid":
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["status"] == "disconnected" and meta["invalidated_cookie_mtime_ns"] == first_mtime_ns
        assert (await svc.get_status("u1"))["status"] == "disconnected"
        cookie_file.write_text('{"cookies":[{"name":"new"}]}', encoding="utf-8")
        os.utime(cookie_file, ns=(first_mtime_ns + 1_000_000, first_mtime_ns + 1_000_000))
        assert (await svc.get_status("u1"))["status"] == "connected"
    else:
        assert not meta_path.exists()


@pytest.mark.asyncio
async def test_yida_service_poll_transitions(tmp_path, monkeypatch):
    svc = await _yida_svc(tmp_path, monkeypatch)
    outputs = {}

    async def fake_run(user_id, command, timeout):
        return outputs["next"], 0

    monkeypatch.setattr(svc, "_run_in_sandbox", fake_run)
    assert (await svc.poll_login("u1"))["status"] == "disconnected"

    await _save_pending()
    outputs["next"] = "Error: timeout waiting for scan"
    r = await svc.poll_login("u1")
    assert r["status"] == "pending" and r["qr_url"] == "https://q" and await ys._get_pending("u1") is not None

    outputs["next"] = json.dumps({"ok": True, "corp_id": "c9", "user_id": "yu9", "base_url": "https://y.aliwork.com", "cookies_count": 12})
    r = await svc.poll_login("u1")
    assert r["status"] == "connected" and r["corp_id"] == "c9" and await ys._get_pending("u1") is None

    await _save_pending("q")
    cookie_file = _write_cookie(tmp_path)
    outputs["next"] = "ENOENT: no such file or directory"
    assert (await svc.poll_login("u1"))["status"] == "connected" and await ys._get_pending("u1") is None
    cookie_file.unlink()

    await _save_pending()
    outputs["next"] = json.dumps({"status": "need_corp_selection", "organizations": [{"corp_id": "c1", "corp_name": "组织一", "main_org": True}]})
    r = await svc.poll_login("u1")
    assert r["status"] == "corp_selection" and r["organizations"][0]["corp_id"] == "c1"

    outputs["next"] = json.dumps({"status": "ok", "corp_id": "c1", "user_id": "yu1", "base_url": "https://x.aliwork.com"})
    r = await svc.poll_login("u1", corp_id="c1")
    assert r["status"] == "connected" and r["corp_id"] == "c1" and await ys._get_pending("u1") is None
    assert json.loads((tmp_path / "u1" / "connection.json").read_text())["corp_id"] == "c1"

    await _save_pending("q")
    assert (await svc.poll_login("u1", corp_id="c1; rm -rf /"))["status"] == "error"
    await ys._clear_pending("u1")


@pytest.mark.asyncio
async def test_yida_run_in_sandbox_heals_stale_sandbox(monkeypatch):
    import core.sandbox.factory as factory

    calls = {"exec": 0, "closed": []}

    class FakeProvider(CompletionMixin):
        async def start_process(self, req, yield_time_ms=10000):
            calls["exec"] += 1
            assert req.session_id == "yida-connect-u1"
            stdout, code = (
                (f"{_NO_WS_MARKER}\n", 97)
                if calls["exec"] == 1
                else ('{"status":"need_qr_scan","qr_url":"https://q","session_file":".cache/qr.json"}', 0)
            )
            return dict(status="exited", session_id=None, stdout=stdout, stderr="", exit_code=code, execution_time_ms=1)

        async def close_session(self, session_id):
            calls["closed"].append(session_id)

    monkeypatch.setattr(factory, "get_sandbox_provider", lambda: FakeProvider())
    await ys._clear_pending("u1")
    assert (await ys.YidaService().start_login("u1"))["status"] == "pending"
    assert calls == {"exec": 2, "closed": ["yida-connect-u1"]}
    await ys._clear_pending("u1")


def test_yida_plugin_installable(db):
    skill = assert_plugin_installable(db, "yida", connection="yida", skills_count=1, check_installed_detail=False)
    assert "宜搭" in (skill.description or "")
    extra = skill.extra_files or {}
    assert len(extra) > 100 and any("subskills/yida-app/" in k for k in extra)
