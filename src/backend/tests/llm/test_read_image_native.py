"""多模态主模型直接看图：``Read`` 返回图片块、原生版 ``read_image``、看图方式判定。"""

from __future__ import annotations

import asyncio
import base64
import threading
from types import SimpleNamespace

import pytest
from agentscope.message import DataBlock
from core.agent.context.additions.attachment_hook import supports_native_images
from core.agent.tools import workspace_access
from core.agent.tools.files import read_image_tool, read_tool
from core.agent.tools.files.read_image_tool import register_read_image
from core.agent.tools.workspace_access import WorkspaceAccess
from core.models.config import ModelConfigService
from core.models.vision import resolve_vision_mode
from core.models.vision import service as svc
from core.workspace.files import artifact_bytes as shared_artifact_bytes
from core.workspace.sandbox.permissions.tool_specs import builtin_tool_permission
from tests.llm.conftest import PNG_1X1, FakeToolkit, stub_model_service, tool_payload


def _image_response_parts(response):
    return tool_payload(response), response.content[1]


def _error(response):
    assert len(response.content) == 1
    return tool_payload(response)["error"]


def _native_read_image():
    tk = FakeToolkit()
    register_read_image(tk, WorkspaceAccess(chat_id="c1", user_id="u1"), vision_mode="native")
    return tk.fns["read_image"]


def _sandbox_with_image(monkeypatch):
    class _Provider:
        async def get_file(self, session, physical, user_id=None):
            return PNG_1X1

    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: _Provider())


def _register_read(vision_mode, monkeypatch):
    _sandbox_with_image(monkeypatch)
    tk = FakeToolkit()
    read_tool.register_read(
        tk, WorkspaceAccess(chat_id="c1", user_id="u1"), vision_mode=vision_mode
    )
    return tk.fns["Read"]


@pytest.mark.parametrize("target", [{"file_id": "art-1"}, {"file_path": "/workspace/shot.png"}])
def test_read_image_returns_pixels(monkeypatch, target):
    monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: PNG_1X1)
    _sandbox_with_image(monkeypatch)
    meta, block = _image_response_parts(asyncio.run(_native_read_image()(**target)))
    (source,) = target.values()
    assert meta == {
        "type": "image",
        "source": source,
        "mime_type": "image/png",
        "size": len(PNG_1X1),
    }
    assert isinstance(block, DataBlock) and block.source.media_type == "image/png"
    assert base64.b64decode(block.source.data) == PNG_1X1


@pytest.mark.parametrize(
    "kwargs,payload_bytes,max_bytes,expected_substr",
    [
        ({}, None, None, "file_path 或 file_id"),
        ({"file_id": "art-1"}, b"PK\x03\x04zip", None, "不是可识别的图片格式"),
        ({"file_path": "/etc/passwd"}, None, None, ""),
        ({"file_id": "art-1"}, PNG_1X1, len(PNG_1X1) - 1, "图片过大"),
    ],
    ids=["requires-target", "rejects-non-image", "rejects-outside-workspace", "refuses-oversized"],
)
def test_read_image_validation_errors(
    monkeypatch, kwargs, payload_bytes, max_bytes, expected_substr
):
    if payload_bytes is not None:
        monkeypatch.setattr(
            shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: payload_bytes
        )
    if max_bytes is not None:
        monkeypatch.setattr(svc, "MAX_IMAGE_BYTES", max_bytes)
    err = _error(asyncio.run(_native_read_image()(**kwargs)))
    assert expected_substr in err if expected_substr else bool(err)


def test_read_image_not_registered_without_any_vision():
    tk = FakeToolkit()
    register_read_image(tk, WorkspaceAccess(chat_id="c1", user_id="u1"), vision_mode="none")
    assert tk.fns == {}


def test_read_returns_pixels_for_native_vision_model(monkeypatch):
    Read = _register_read("native", monkeypatch)
    meta, block = _image_response_parts(asyncio.run(Read(file_path="/workspace/shot.png")))
    assert meta["type"] == "image" and meta["file_path"] == "/workspace/shot.png"
    assert isinstance(block, DataBlock) and "直接以图片返回" in Read.__doc__


def test_read_transcribes_for_bridge_mode(monkeypatch):
    async def _fake_evidence(content, file_path):
        return {"type": "image_evidence", "file_path": file_path, "evidence": "一张图"}

    monkeypatch.setattr(read_tool, "_image_evidence", _fake_evidence)
    Read = _register_read("bridge", monkeypatch)
    resp = asyncio.run(Read(file_path="/workspace/shot.png"))
    assert len(resp.content) == 1 and tool_payload(resp)["type"] == "image_evidence"
    assert "read_image(file_path=..., focus=...)" in Read.__doc__


def test_read_falls_back_to_binary_without_vision(monkeypatch):
    Read = _register_read("none", monkeypatch)
    resp = asyncio.run(Read(file_path="/workspace/shot.png"))
    assert len(resp.content) == 1 and tool_payload(resp)["type"] == "binary"
    assert "read_image" not in Read.__doc__


def test_vision_mode_follows_the_model_that_answers(monkeypatch):
    stub_model_service(monkeypatch, main_vision=False, provider_vision=True)
    assert resolve_vision_mode("prov-1") == "native" and supports_native_images("prov-1") is True
    assert resolve_vision_mode("") == "none" and supports_native_images("") is False
    stub_model_service(monkeypatch, main_vision=True)
    assert resolve_vision_mode() == "native"

    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(ModelConfigService, "get_instance", staticmethod(_boom))
    assert resolve_vision_mode("") == "none" and supports_native_images("") is False


def test_read_image_is_governed_by_local_path_permission():
    spec = builtin_tool_permission("read_image")
    assert spec is not None and "file_path:read" in spec.key


def test_scoped_image_path_is_resolved_off_the_event_loop(monkeypatch):
    """A project scope can make to_physical_path read team_folders: never on the loop."""
    seen = []

    def _physical(path, user_id, *, session_id=None, scope=None):
        seen.append((threading.current_thread() is threading.main_thread(), scope))
        return "/physical/" + path

    monkeypatch.setattr(workspace_access, "to_physical_path", _physical)
    monkeypatch.setattr(workspace_access, "current_scope_error", lambda *args, **kwargs: None)
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    _sandbox_with_image(monkeypatch)
    scope = SimpleNamespace(project_id="p")

    for project in (scope, None):
        access = WorkspaceAccess(user_id="u", chat_id="s", scope=project)
        assert asyncio.run(read_image_tool._image_at(access, "a.png")) == PNG_1X1
    # Scoped: resolved in a worker thread. Unscoped: pure, stays inline.
    assert seen == [(False, scope), (True, None)]
