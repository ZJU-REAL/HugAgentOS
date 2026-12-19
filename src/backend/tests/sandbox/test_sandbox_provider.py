"""Behavioral regression coverage."""

from __future__ import annotations

import httpx
import pytest

import core.sandbox.providers.edition as edition
from core.sandbox import ProcessRequest, SandboxConnectError, SandboxError, get_sandbox_provider
from tests.sandbox.provider_test_support import _reload_settings_and_factory

pytestmark = pytest.mark.usefixtures("provider_database")


def _patch_runner_client(monkeypatch, post_fn):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, json=None):
            return post_fn(url, json)

    monkeypatch.setattr("core.sandbox.providers.script_runner.provider.httpx.AsyncClient", FakeClient)


def _fake_response(payload: dict):
    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return payload

    return FakeResponse()


def _runner_provider(monkeypatch, **env):
    f = _reload_settings_and_factory(monkeypatch, SANDBOX_PROVIDER="script_runner", **env)
    f.reset_provider_cache()
    return get_sandbox_provider()._ordinary


def test_factory_default_is_script_runner(monkeypatch):
    monkeypatch.delenv("SANDBOX_PROVIDER", raising=False)
    f = _reload_settings_and_factory(monkeypatch)
    f.reset_provider_cache()
    p = f.get_sandbox_provider()
    assert p.name == "script_runner"
    assert type(p).__name__ == "SessionSandboxRouter"
    assert type(p._ordinary).__name__ == "ScriptRunnerProvider"
    assert p._for("ordinary-chat") is p._ordinary


def test_factory_unknown_raises(monkeypatch):
    f = _reload_settings_and_factory(monkeypatch, SANDBOX_PROVIDER="nonsense")
    f.reset_provider_cache()
    with pytest.raises(ValueError, match="未知 SANDBOX_PROVIDER"):
        f.get_sandbox_provider()


async def test_script_runner_provider_execute_sends_correct_body(monkeypatch):
    p = _runner_provider(monkeypatch, SANDBOX_RUNNER_URL="http://test-runner:8900")
    captured = {}

    def post(url, json=None):
        captured.update(url=url, body=json)
        return _fake_response(
            {"stdout": "hello", "stderr": "", "exit_code": 0, "execution_time_ms": 12, "status": "exited", "session_id": None}
        )

    _patch_runner_client(monkeypatch, post)
    result = await p.run_to_completion(
        ProcessRequest(
            script_content="print(1)",
            script_name="exec.py",
            language="python",
            params={"foo": "bar"},
            timeout=30,
            session_id="chat-1",
            user_id="user-1",
        )
    )

    assert captured["url"] == "http://test-runner:8900/processes/start"
    for key, val in (
        ("script_content", "print(1)"),
        ("script_name", "exec.py"),
        ("language", "python"),
        ("params", {"foo": "bar"}),
        ("timeout", 30),
        ("session_id", "chat-1"),
        ("user_id", "user-1"),
    ):
        assert captured["body"][key] == val
    assert (result.stdout, result.exit_code, result.execution_time_ms) == ("hello", 0, 12)


@pytest.mark.parametrize(
    ("exc", "expected_cls", "match", "expect_single_call"),
    [
        pytest.param(httpx.ReadTimeout("simulated"), SandboxError, "uncertain", True, id="never_retries_ambiguous_start"),
        pytest.param(httpx.ConnectError("dial tcp: refused"), SandboxConnectError, "无法连接", False, id="maps_connect_error"),
    ],
)
async def test_script_runner_provider_transport_errors(monkeypatch, exc, expected_cls, match, expect_single_call):
    p = _runner_provider(monkeypatch)
    calls = 0

    def post(url, json=None):
        nonlocal calls
        calls += 1
        raise exc

    _patch_runner_client(monkeypatch, post)
    with pytest.raises(expected_cls, match=match):
        await p.run_to_completion(ProcessRequest(script_content="x", script_name="x.py", language="python", timeout=10))
    if expect_single_call:
        assert calls == 1


async def test_script_runner_provider_file_and_lifecycle_calls_are_session_scoped(monkeypatch):
    provider = _runner_provider(monkeypatch, SANDBOX_RUNNER_URL="http://test-runner:8900")
    calls = []

    def post(url, json=None):
        calls.append((url, json))
        return _fake_response({"content_b64": "aGVsbG8=", "touched": True})

    _patch_runner_client(monkeypatch, post)
    await provider.put_file("chat-1", "/workspace/report.txt", b"hello", user_id="user-1")
    assert await provider.get_file("chat-1", "/workspace/report.txt", user_id="user-1") == b"hello"
    assert await provider.touch_session("chat-1") is True
    await provider.close_session("chat-1")

    assert calls == [
        (
            "http://test-runner:8900/put_file",
            {"session_id": "chat-1", "user_id": "user-1", "path": "/workspace/report.txt", "content_b64": "aGVsbG8="},
        ),
        ("http://test-runner:8900/get_file", {"session_id": "chat-1", "user_id": "user-1", "path": "/workspace/report.txt"}),
        ("http://test-runner:8900/sessions/touch", {"session_id": "chat-1"}),
        ("http://test-runner:8900/sessions/close", {"session_id": "chat-1"}),
    ]
    assert await provider.current_sandbox_id("chat-1") == "script_runner:chat-1"


def test_explicit_opensandbox_does_not_fall_back_on_missing_dependency(monkeypatch):
    factory = _reload_settings_and_factory(monkeypatch, SANDBOX_PROVIDER="opensandbox")

    def missing_provider():
        raise ModuleNotFoundError("missing SDK dependency")

    monkeypatch.setattr(edition, "PersistentSandboxProvider", missing_provider)
    with pytest.raises(ModuleNotFoundError, match="missing SDK dependency"):
        factory.get_sandbox_provider()


async def test_cloud_file_operations_require_direct_mount_provider(monkeypatch):
    factory = _reload_settings_and_factory(monkeypatch, SANDBOX_PROVIDER="script_runner", DEPLOY_PROFILE="team")
    monkeypatch.setattr("core.config.local_mode.local_mode_enabled", lambda: False)
    provider = factory.get_sandbox_provider()
    with pytest.raises(SandboxError, match="OpenSandbox"):
        await provider.put_file("chat-1", "/workspace/report.txt", b"data", user_id="user-1")
