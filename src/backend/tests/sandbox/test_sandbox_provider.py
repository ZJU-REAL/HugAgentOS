"""Provider selection and the script-runner HTTP contract."""

from __future__ import annotations

import httpx
import pytest

import core.workspace.sandbox.providers.edition as edition
from core.workspace.sandbox import ProcessRequest, SandboxConnectError, SandboxError, get_sandbox_provider
from core.workspace.sandbox.oslayer import SandboxLaunch
from tests.sandbox.provider_test_support import _reload_settings_and_factory

pytestmark = pytest.mark.usefixtures("provider_database")


class _RunnerApi:
    """The sidecar as the provider sees it: records each call, then answers or raises."""

    def __init__(self, monkeypatch, answer):
        self.calls, self.answer = [], answer
        monkeypatch.setattr(
            "core.workspace.sandbox.providers.script_runner.httpx.AsyncClient", lambda **_: self
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def post(self, url, json=None):
        self.calls.append((url, json))
        if isinstance(self.answer, Exception):
            raise self.answer
        return httpx.Response(200, json=self.answer, request=httpx.Request("POST", url))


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
    assert p._for("ordinary-chat") is p._ordinary


def test_factory_unknown_raises(monkeypatch):
    f = _reload_settings_and_factory(monkeypatch, SANDBOX_PROVIDER="nonsense")
    f.reset_provider_cache()
    with pytest.raises(ValueError, match="未知 SANDBOX_PROVIDER"):
        f.get_sandbox_provider()


async def test_script_runner_provider_execute_sends_correct_body(monkeypatch):
    p = _runner_provider(monkeypatch, SANDBOX_RUNNER_URL="http://test-runner:8900")
    answer = {"stdout": "hello", "stderr": "", "exit_code": 0, "execution_time_ms": 12}
    api = _RunnerApi(monkeypatch, {**answer, "status": "exited", "session_id": None})
    launch = SandboxLaunch(backend="bwrap", argv_prefix=("bwrap", "--"), env={"A": "B"})
    fields = dict(
        script_content="print(1)",
        script_name="exec.py",
        language="python",
        params={"foo": "bar"},
        timeout=30,
        session_id="chat-1",
        user_id="user-1",
    )
    result = await p.run_to_completion(ProcessRequest(**fields, sandbox_launch=launch))

    url, body = api.calls[0]
    assert url == "http://test-runner:8900/processes/start"
    assert {key: body[key] for key in fields} == fields
    # Losing the launch here would run the command unconfined.
    assert body["sandbox_launch"] == launch.to_json()
    assert (result.stdout, result.exit_code, result.execution_time_ms) == ("hello", 0, 12)


@pytest.mark.parametrize(
    "exc,expected,match",
    [
        (httpx.ReadTimeout("simulated"), SandboxError, "uncertain"),
        (httpx.ConnectError("dial tcp: refused"), SandboxConnectError, "无法连接"),
    ],
)
async def test_script_runner_provider_transport_errors(monkeypatch, exc, expected, match):
    p = _runner_provider(monkeypatch)
    api = _RunnerApi(monkeypatch, exc)
    with pytest.raises(expected, match=match):
        await p.run_to_completion(
            ProcessRequest(script_content="x", script_name="x.py", language="python", timeout=10)
        )
    if isinstance(exc, httpx.ReadTimeout):
        assert len(api.calls) == 1  # an ambiguous start is never retried


async def test_script_runner_provider_file_and_lifecycle_calls_are_session_scoped(monkeypatch):
    provider = _runner_provider(monkeypatch, SANDBOX_RUNNER_URL="http://test-runner:8900")
    api = _RunnerApi(monkeypatch, {"content_b64": "aGVsbG8=", "touched": True})
    await provider.put_file("chat-1", "/workspace/report.txt", b"hello", user_id="user-1")
    assert await provider.get_file("chat-1", "/workspace/report.txt", user_id="user-1") == b"hello"
    assert await provider.touch_session("chat-1") is True
    await provider.close_session("chat-1")

    assert api.calls == [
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
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    provider = factory.get_sandbox_provider()
    with pytest.raises(SandboxError, match="OpenSandbox"):
        await provider.put_file("chat-1", "/workspace/report.txt", b"data", user_id="user-1")
