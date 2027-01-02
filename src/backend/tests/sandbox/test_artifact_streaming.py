"""Streaming sandbox artifact export tests."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from core.workspace.sandbox.errors import SandboxFileTooLargeError
from core.workspace.sandbox.providers.base import stream_to_file
from core.workspace.sandbox.providers.script_runner import ScriptRunnerProvider
from core.workspace.sandbox.runner import server as runner_server
from fastapi import HTTPException
from tests.sandbox.provider_test_support import install_session_scope
from tests.sandbox.test_cloud_process_sessions import _patch_runner_transport


class _CaptureToolkit:
    def append(self, tool):
        function = tool._func
        self.function = function


async def _chunks(*parts: bytes):
    for part in parts:
        yield part


async def test_stream_to_file_enforces_the_limit_and_removes_a_partial_file(tmp_path):
    exact, over = tmp_path / "exact.bin", tmp_path / "too-large.bin"
    assert await stream_to_file(_chunks(b"1234", b"5678"), exact, max_bytes=8) == 8
    assert exact.read_bytes() == b"12345678"
    with pytest.raises(SandboxFileTooLargeError) as exc_info:
        await stream_to_file(_chunks(b"12345678", b"9"), over, max_bytes=8)
    assert (exc_info.value.actual_size, exc_info.value.max_size) == (9, 8)
    assert not over.exists()


@pytest.mark.asyncio
async def test_script_runner_raw_endpoint_enforces_limit(monkeypatch, tmp_path):
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(tmp_path))
    workspace = runner_server._session_workspace("chat-1", create=True)
    within = workspace / "within.pdf"
    within.write_bytes(b"12345678")
    over = workspace / "over.pdf"
    over.write_bytes(b"123456789")
    monkeypatch.setattr(runner_server, "MAX_ARTIFACT_EXPORT_BYTES", 8)

    response = await runner_server.get_file_raw(
        runner_server.GetFileRequest(session_id="chat-1", path="within.pdf")
    )
    assert Path(response.path) == within
    assert response.headers["x-artifact-size"] == "8"

    with pytest.raises(HTTPException) as exc_info:
        await runner_server.get_file_raw(
            runner_server.GetFileRequest(session_id="chat-1", path="over.pdf")
        )
    assert exc_info.value.status_code == 413


async def test_script_runner_streams_file_to_path(monkeypatch, tmp_path):
    requests = []

    def respond(request):
        requests.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, headers={"x-artifact-size": "8"}, content=b"12345678")

    _patch_runner_transport(monkeypatch, respond)
    destination = tmp_path / "script-runner.pdf"
    written = await ScriptRunnerProvider().get_file_to_path(
        "chat-1", "/workspace/report.pdf", destination, max_bytes=8
    )
    assert written == 8 and destination.read_bytes() == b"12345678"
    body = {"session_id": "chat-1", "user_id": None, "path": "/workspace/report.pdf"}
    assert requests == [("POST", "/get_file_raw", body)]


async def test_script_runner_reports_sidecar_limit(monkeypatch, tmp_path):
    _patch_runner_transport(
        monkeypatch, lambda request: httpx.Response(413, json={"detail": "file too large: 9 > 8"})
    )
    destination = tmp_path / "too-large.bin"
    with pytest.raises(SandboxFileTooLargeError) as exc_info:
        await ScriptRunnerProvider().get_file_to_path(
            "chat-1", "/workspace/too-large.bin", destination, max_bytes=10
        )
    assert (exc_info.value.actual_size, exc_info.value.max_size) == (9, 8)
    assert not destination.exists()


class _CubeStream:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def __aiter__(self):
        return _chunks(b"1234", b"5678")


def _remote_provider(kind, size):
    """A cloud provider whose sandbox holds one file of ``size``; records what is streamed."""
    streamed = []

    async def info(paths, **_kwargs):
        found = SimpleNamespace(size=size)
        return {paths[0]: found} if kind == "opensandbox" else found

    async def read(path, **kwargs):
        streamed.append(path)
        if kind == "opensandbox":
            return _chunks(b"1234", b"5678")
        assert kwargs["format"] == "stream"
        return _CubeStream()

    files = SimpleNamespace(get_file_info=info, read_bytes_stream=read, get_info=info, read=read)
    module = pytest.importorskip(f"core.workspace.sandbox.providers.{kind}.provider")
    if kind == "opensandbox":
        provider = module.OpenSandboxProvider.__new__(module.OpenSandboxProvider)

        async def get_session(session_id, *, user_id):
            assert (session_id, user_id) == ("chat-1", "user-1")
            return SimpleNamespace(sandbox=SimpleNamespace(files=files))

        provider._get_or_create_session = get_session
        install_session_scope(provider)
        return provider, streamed
    provider = module.CubeSandboxProvider.__new__(module.CubeSandboxProvider)
    provider._request_timeout_s = 120

    @asynccontextmanager
    async def session_sandbox(session_id):
        assert session_id == "chat-1"
        yield SimpleNamespace(files=files)

    provider._session_sandbox = session_sandbox
    return provider, streamed


@pytest.mark.parametrize("kind", ["opensandbox", "cube"])
async def test_remote_providers_stream_file_to_path(kind, tmp_path):
    provider, streamed = _remote_provider(kind, size=8)
    destination = tmp_path / "report.pdf"
    written = await provider.get_file_to_path(
        "chat-1", "/workspace/report.pdf", destination, max_bytes=8, user_id="user-1"
    )
    assert written == 8 and destination.read_bytes() == b"12345678"
    assert streamed == ["/workspace/report.pdf"]


@pytest.mark.parametrize("kind", ["opensandbox", "cube"])
async def test_remote_providers_reject_known_size_before_stream(kind, tmp_path):
    provider, streamed = _remote_provider(kind, size=9)
    destination = tmp_path / "large.bin"
    with pytest.raises(SandboxFileTooLargeError) as exc_info:
        await provider.get_file_to_path(
            "chat-1", "/workspace/large.bin", destination, max_bytes=8, user_id="user-1"
        )
    assert exc_info.value.actual_size == 9
    assert streamed == [] and not destination.exists()


def test_artifact_store_persists_from_file_without_byte_upload(monkeypatch, tmp_path):
    from core.workspace.files.artifacts import store

    source = tmp_path / "source.pdf"
    source.write_bytes(b"streamed-pdf")
    artifact_dir = tmp_path / "artifacts"
    monkeypatch.setattr(store, "_STORE_DIR", artifact_dir)
    monkeypatch.setattr(store, "_storage_type", lambda: "local")

    item = store.save_artifact_file(
        file_path=source,
        name="report.pdf",
        mime_type="application/pdf",
        extension="pdf",
    )

    assert item["size"] == len(b"streamed-pdf")
    assert Path(item["path"]).read_bytes() == b"streamed-pdf"
    assert item["storage_key"].endswith(".pdf")


def test_artifact_store_uses_file_upload_for_oss(monkeypatch, tmp_path):
    from core.workspace.files.artifacts import store

    source = tmp_path / "source.pdf"
    source.write_bytes(b"streamed-pdf")
    storage = Mock()
    storage.download_bytes.side_effect = FileNotFoundError
    monkeypatch.setattr(store, "_STORE_DIR", tmp_path / "artifacts")
    monkeypatch.setattr(store, "_storage_type", lambda: "oss")
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: storage)

    item = store.save_artifact_file(
        file_path=source, name="report.pdf", mime_type="application/pdf", extension="pdf"
    )

    storage.upload.assert_called_once_with(str(source), item["storage_key"])
    assert item["path"] is None
    # 登记只镜像这一条记录，不再整份重传索引
    uploaded = [call.args for call in storage.upload_bytes.call_args_list]
    assert uploaded and uploaded[-1][1] == store._record_oss_key(item["file_id"])
    assert all(content != b"streamed-pdf" for content, _ in uploaded)


async def test_sandbox_get_artifact_streams_then_removes_temp_file(monkeypatch):
    from tests.db_support import memory_engine, session_factory, share_factory

    share_factory(monkeypatch, session_factory(memory_engine()))
    import core.workspace.sandbox as sandbox_package
    from core.agent.tools.sandbox import artifact_tools as sandbox_tool
    from core.agent.tools.workspace_access import WorkspaceAccess

    captured = {}

    class _Provider:
        async def get_file_to_path(self, session_id, path, destination, *, max_bytes, user_id):
            captured["request"] = (session_id, path.rsplit("/", 1)[1], user_id)
            destination.write_bytes(b"pdf-data")
            return 8

    def _store(file_path, **kwargs):
        captured["temp"] = Path(file_path)
        assert captured["temp"].read_bytes() == b"pdf-data"
        return {**kwargs, "file_id": "fid-report", "url": "/files/fid-report", "size": 8}

    from core.foundation.config import settings as settings_module

    # One workspace per container; script_runner, the default, adds a directory per session.
    settings = settings_module.settings
    monkeypatch.setattr(
        settings_module,
        "settings",
        replace(settings, sandbox=replace(settings.sandbox, provider="opensandbox")),
    )
    monkeypatch.setattr(sandbox_package, "get_sandbox_provider", lambda: _Provider())
    monkeypatch.setattr("core.agent.tools.sandbox.deliveries.store_generated_file_path", _store)
    toolkit = _CaptureToolkit()
    sandbox_tool.register_sandbox_get_artifact(
        toolkit, WorkspaceAccess(chat_id="chat-1", user_id="user-1")
    )
    response = await toolkit.function("/workspace/report.pdf", "报告.pdf")

    payload = json.loads(response.content[0].text)
    assert payload["ok"] is True and payload["file_id"] == "fid-report"
    assert captured["request"] == ("chat-1", "report.pdf", "user-1")
    assert not captured["temp"].exists()


@pytest.mark.asyncio
async def test_sandbox_get_artifact_returns_structured_oversize_hint(monkeypatch):
    import core.workspace.sandbox as sandbox_package
    from core.agent.tools.sandbox import artifact_tools as sandbox_tool
    from core.agent.tools.workspace_access import WorkspaceAccess

    class _Provider:
        async def get_file_to_path(self, *args, **kwargs):
            raise SandboxFileTooLargeError(
                actual_size=100 * 1024 * 1024 + 1,
                max_size=100 * 1024 * 1024,
            )

    monkeypatch.setattr(sandbox_package, "get_sandbox_provider", lambda: _Provider())
    toolkit = _CaptureToolkit()
    sandbox_tool.register_sandbox_get_artifact(toolkit, WorkspaceAccess(chat_id="chat-1"))

    response = await toolkit.function("/workspace/large.pdf")
    payload = json.loads(response.content[0].text)
    assert payload["code"] == "sandbox_artifact_too_large"
    assert payload["max_size"] == 100 * 1024 * 1024
    assert "PDF" in payload["suggestion"]
