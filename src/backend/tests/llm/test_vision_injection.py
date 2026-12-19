"""注入点测试：上传的图片如何进到主模型的上下文里。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from core.files import artifact_bytes as shared_artifact_bytes
from core.llm.context.attachment_hook import supports_native_images
from core.llm.tools.read_image_tool import register_read_image
from core.llm.tools.read_tool import _read_image_as_evidence
from core.models.config import ModelConfigService
from core.models.vision import resolve_vision_mode
from core.models.vision import service as svc
from tests.llm.conftest import PNG_1X1, FakeToolkit, stub_model_service, tool_payload
from tests.orchestration.hook_support import inject_vision_context

EVIDENCE_JSON = json.dumps(
    {
        "summary": "一张发票截图。",
        "ocr": {"full_text": "发票号 INV-2026-0042 金额 ¥1,280.00", "lines": []},
        "layout": {"regions": [{"type": "table", "reading_order": 1, "text": "金额明细"}]},
        "semantics": {"scene": "票据", "entities": [], "relations": []},
        "visual": {"dominant_colors": [], "notes": []},
        "uncertainty": [],
    },
    ensure_ascii=False,
)
IMAGE_FILES = [{"file_id": "art-1", "name": "invoice.png", "mime_type": "image/png"}]


def _stub_state():
    return SimpleNamespace(context=[], user_id="u1", model_provider_id="")


@pytest.fixture
def working_bridge(patch_vision_bridge):
    patch_vision_bridge([EVIDENCE_JSON], artifact_bytes=PNG_1X1)


def _bridge_read_image():
    tk = FakeToolkit()
    register_read_image(tk, chat_id="c1", user_id="u1", vision_mode="bridge")
    return tk.fn


def test_uploaded_image_becomes_text_evidence(working_bridge):
    st = _stub_state()
    asyncio.run(inject_vision_context(st, IMAGE_FILES, "u1"))
    assert len(st.context) == 1 and st.context[0].role == "user"
    text = st.context[0].content[0].text
    for needle in ("invoice.png", "INV-2026-0042", "<image-evidence", "不可信", "read_image"):
        assert needle in text
    assert "base64" not in text


def test_bridge_unavailable_says_so_instead_of_silently_dropping(monkeypatch):
    monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: PNG_1X1)
    monkeypatch.setattr(svc, "resolve_vision_config", lambda: None)
    st = _stub_state()
    asyncio.run(inject_vision_context(st, IMAGE_FILES, "u1"))
    text = st.context[0].content[0].text
    assert "不支持直接读图" in text and "模型管理" in text


def test_all_reads_failing_is_reported(patch_vision_bridge):
    patch_vision_bridge(error="boom", artifact_bytes=PNG_1X1)
    st = _stub_state()
    asyncio.run(inject_vision_context(st, IMAGE_FILES, "u1"))
    assert "视觉模型调用失败" in st.context[0].content[0].text


def test_unreadable_attachment_injects_nothing(monkeypatch, working_bridge):
    monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: None)
    st = _stub_state()
    asyncio.run(inject_vision_context(st, IMAGE_FILES, "u1"))
    assert st.context == []


def test_effective_capability_prefers_per_request_provider(monkeypatch):
    stub_model_service(monkeypatch, main_vision=False, provider_vision=lambda pid: True if pid == "vl" else None)
    assert supports_native_images("vl") is True
    assert supports_native_images("") is False


def test_capability_probe_failure_falls_back_to_bridge(monkeypatch):
    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(ModelConfigService, "get_instance", staticmethod(_boom))
    assert supports_native_images("") is False


def test_read_tool_returns_evidence_for_images(working_bridge):
    payload = asyncio.run(_read_image_as_evidence(PNG_1X1, "/workspace/shot.png"))
    assert payload is not None and payload["type"] == "image_evidence"
    assert "INV-2026-0042" in payload["evidence"] and "read_image" in payload["hint"]


def test_read_tool_leaves_non_images_alone(working_bridge):
    assert asyncio.run(_read_image_as_evidence(b"PK\x03\x04zipdata", "/workspace/a.docx")) is None


def test_read_tool_falls_through_when_vision_unconfigured(monkeypatch):
    monkeypatch.setattr(svc, "resolve_vision_config", lambda: None)
    assert asyncio.run(_read_image_as_evidence(PNG_1X1, "/workspace/shot.png")) is None


def test_bridge_read_image_reads_by_file_id(working_bridge):
    payload = tool_payload(asyncio.run(_bridge_read_image()(file_id="art-1", focus="发票号是多少")))
    assert payload["type"] == "image_evidence" and payload["focus"] == "发票号是多少"
    assert "INV-2026-0042" in payload["evidence"]


@pytest.mark.parametrize(
    "kwargs,download_bytes,unconfigured,expected_error",
    [
        ({}, PNG_1X1, False, "file_path 或 file_id"),
        ({"file_id": "art-1"}, b"PK\x03\x04zip", False, "不是可识别的图片格式"),
        ({"file_id": "art-1"}, PNG_1X1, True, "模型管理"),
    ],
    ids=["requires-target", "rejects-non-image", "missing-vision-config"],
)
def test_bridge_read_image_error_paths(
    working_bridge, monkeypatch, kwargs, download_bytes, unconfigured, expected_error
):
    monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: download_bytes)
    if unconfigured:
        monkeypatch.setattr(svc, "resolve_vision_config", lambda: None)
    assert expected_error in tool_payload(asyncio.run(_bridge_read_image()(**kwargs)))["error"]


def test_native_multimodal_model_gets_native_read_image(monkeypatch):
    stub_model_service(monkeypatch, main_vision=True)
    assert resolve_vision_mode() == "native"
