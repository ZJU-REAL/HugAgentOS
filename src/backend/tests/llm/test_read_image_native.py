"""多模态主模型直接看图：``Read`` 返回图片块、原生版 ``read_image``、看图方式判定。"""
from __future__ import annotations

import asyncio
import base64
import inspect
from types import SimpleNamespace

import pytest
from agentscope.message import DataBlock, TextBlock
from core.files import artifact_bytes as shared_artifact_bytes
from core.llm.tools import read_image_tool, read_tool
from core.llm.tools._common import resp_image
from core.llm.tools.read_image_tool import register_read_image
from core.models.config import ModelConfigService
from core.models.vision import resolve_vision_mode
from core.models.vision import service as svc
from core.sandbox.permissions.tool_specs import builtin_tool_permission
from tests.llm.conftest import PNG_1X1, FakeToolkit, stub_model_service, tool_payload


def _image_response_parts(response):
    return tool_payload(response), response.content[1]


def _error(response):
    assert len(response.content) == 1
    return tool_payload(response)["error"]


def _native_read_image():
    tk = FakeToolkit()
    register_read_image(tk, chat_id="c1", user_id="u1", vision_mode="native")
    return tk.fns["read_image"]


def _register_read(vision_mode, monkeypatch):
    class _Provider:
        async def get_file(self, session, physical, user_id=None):
            return PNG_1X1

    monkeypatch.setattr("core.sandbox.get_sandbox_provider", lambda: _Provider())
    tk = FakeToolkit()
    read_tool.register_read(tk, chat_id="c1", user_id="u1", vision_mode=vision_mode)
    return tk.fns["Read"]


def test_resp_image_carries_pixels_as_data_block():
    resp = asyncio.run(resp_image(PNG_1X1, "image/png", name="/workspace/a.png", meta={"file_path": "/workspace/a.png"}))
    meta, block = _image_response_parts(resp)
    assert isinstance(resp.content[0], TextBlock) and isinstance(block, DataBlock)
    assert meta == {"type": "image", "mime_type": "image/png", "size": len(PNG_1X1), "file_path": "/workspace/a.png"}
    assert block.source.media_type == "image/png"
    assert base64.b64decode(block.source.data) == PNG_1X1
    assert block.name == "/workspace/a.png"


def test_read_image_returns_pixels_by_file_id(monkeypatch):
    monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: PNG_1X1)
    meta, block = _image_response_parts(asyncio.run(_native_read_image()(file_id="art-1")))
    assert meta == {"type": "image", "source": "art-1", "mime_type": "image/png", "size": len(PNG_1X1)}
    assert base64.b64decode(block.source.data) == PNG_1X1


def test_read_image_returns_pixels_by_file_path(monkeypatch):
    async def _fake_read(file_path, session, user_id, scope=None):
        return PNG_1X1

    monkeypatch.setattr(read_image_tool, "_read_path_bytes", _fake_read)
    meta, block = _image_response_parts(asyncio.run(_native_read_image()(file_path="/workspace/shot.png")))
    assert meta["source"] == "/workspace/shot.png" and block.source.media_type == "image/png"


def test_native_read_image_has_no_focus_argument():
    assert "focus" not in inspect.signature(_native_read_image()).parameters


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
def test_read_image_validation_errors(monkeypatch, kwargs, payload_bytes, max_bytes, expected_substr):
    if payload_bytes is not None:
        monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: payload_bytes)
    if max_bytes is not None:
        monkeypatch.setattr(svc, "MAX_IMAGE_BYTES", max_bytes)
    err = _error(asyncio.run(_native_read_image()(**kwargs)))
    assert expected_substr in err if expected_substr else bool(err)


def test_read_image_not_registered_without_any_vision():
    tk = FakeToolkit()
    register_read_image(tk, chat_id="c1", user_id="u1", vision_mode="none")
    assert tk.fns == {}


def test_read_returns_pixels_for_native_vision_model(monkeypatch):
    Read = _register_read("native", monkeypatch)
    meta, block = _image_response_parts(asyncio.run(Read(file_path="/workspace/shot.png")))
    assert meta["type"] == "image" and meta["file_path"] == "/workspace/shot.png"
    assert isinstance(block, DataBlock) and "直接以图片返回" in Read.__doc__


def test_read_transcribes_for_bridge_mode(monkeypatch):
    async def _fake_evidence(content_bytes, file_path):
        return {"type": "image_evidence", "file_path": file_path, "evidence": "一张图"}

    monkeypatch.setattr(read_tool, "_read_image_as_evidence", _fake_evidence)
    Read = _register_read("bridge", monkeypatch)
    resp = asyncio.run(Read(file_path="/workspace/shot.png"))
    assert len(resp.content) == 1 and tool_payload(resp)["type"] == "image_evidence"
    assert "read_image(file_path=..., focus=...)" in Read.__doc__


def test_read_falls_back_to_binary_without_vision(monkeypatch):
    Read = _register_read("none", monkeypatch)
    resp = asyncio.run(Read(file_path="/workspace/shot.png"))
    assert len(resp.content) == 1 and tool_payload(resp)["type"] == "binary"
    assert "read_image" not in Read.__doc__


def test_vision_mode_prefers_selected_provider(monkeypatch):
    stub_model_service(monkeypatch, main_vision=False, provider_vision=True)
    assert resolve_vision_mode("prov-1") == "native"
    assert resolve_vision_mode("") == "none"


def test_vision_mode_probe_failure_means_none(monkeypatch):
    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(ModelConfigService, "get_instance", staticmethod(_boom))
    assert resolve_vision_mode("") == "none"


def test_read_image_is_governed_by_local_path_permission():
    spec = builtin_tool_permission("read_image")
    assert spec is not None and "file_path:read" in spec.key



def test_scoped_path_resolution_runs_off_the_event_loop(monkeypatch):
    """A project scope can make to_physical_path read team_folders: never on the loop."""
    import threading

    from core.llm.tools import read_image_tool

    seen = []

    def _physical(path, user_id, *, session_id=None, scope=None):
        seen.append((threading.current_thread() is threading.main_thread(), scope))
        return "/physical/" + path

    class _Provider:
        async def get_file(self, session, physical, user_id=None):
            return PNG_1X1

    monkeypatch.setattr(read_image_tool, "to_physical_path", _physical)
    monkeypatch.setattr("core.config.local_mode.local_mode_enabled", lambda: False)
    monkeypatch.setattr("core.sandbox.get_sandbox_provider", lambda: _Provider())
    scope = SimpleNamespace(project_id="p")

    assert asyncio.run(read_image_tool._read_path_bytes("a.png", "s", "u", scope)) == PNG_1X1
    assert asyncio.run(read_image_tool._read_path_bytes("a.png", "s", "u")) == PNG_1X1
    # Scoped: resolved in a worker thread. Unscoped: pure, stays inline.
    assert seen == [(False, scope), (True, None)]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
