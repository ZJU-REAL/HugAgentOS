"""注入点测试：上传的图片如何进到主模型的上下文里。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from core.agent.context.additions import attachment_hook
from core.agent.loop.streaming.streaming_agent import StreamingAgent
from core.agent.tools.files.read_image_tool import register_read_image
from core.agent.tools.files.read_tool import _image_evidence
from core.agent.tools.workspace_access import WorkspaceAccess
from core.models.vision import service as svc
from core.workspace.files import artifact_bytes as shared_artifact_bytes
from tests.llm.conftest import PNG_1X1, FakeToolkit, tool_payload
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


def _state(**kw):
    return SimpleNamespace(
        **{
            "uploaded_files": list(IMAGE_FILES),
            "historical_files": [],
            "user_id": "u1",
            "model_provider_id": "",
            "context": [],
            "vision_evidence_text": "",
            **kw,
        }
    )


@pytest.fixture
def working_bridge(patch_vision_bridge):
    patch_vision_bridge([EVIDENCE_JSON], artifact_bytes=PNG_1X1)


def _bridge_read_image():
    tk = FakeToolkit()
    register_read_image(tk, WorkspaceAccess(chat_id="c1", user_id="u1"), vision_mode="bridge")
    return tk.fn


def test_uploaded_image_becomes_text_evidence(working_bridge):
    st = _state()
    asyncio.run(inject_vision_context(st, IMAGE_FILES, "u1"))
    assert len(st.context) == 1 and st.context[0].role == "user"
    text = st.context[0].content[0].text
    for needle in ("invoice.png", "INV-2026-0042", "<image-evidence", "不可信", "read_image"):
        assert needle in text
    assert "base64" not in text


@pytest.mark.parametrize("configured,expected", [(False, "模型管理"), (True, "视觉模型调用失败")])
def test_bridge_unavailable_says_so_instead_of_silently_dropping(
    patch_vision_bridge, monkeypatch, configured, expected
):
    patch_vision_bridge(error="boom", artifact_bytes=PNG_1X1)
    if not configured:
        monkeypatch.setattr(svc, "resolve_vision_config", lambda: None)
    st = _state()
    asyncio.run(inject_vision_context(st, IMAGE_FILES, "u1"))
    assert expected in st.context[0].content[0].text


def test_unreadable_attachment_injects_nothing(monkeypatch, working_bridge):
    monkeypatch.setattr(shared_artifact_bytes, "download_artifact_bytes", lambda *a, **kw: None)
    st = _state()
    asyncio.run(inject_vision_context(st, IMAGE_FILES, "u1"))
    assert st.context == []


def test_read_tool_returns_evidence_only_when_it_can(working_bridge, monkeypatch):
    payload = asyncio.run(_image_evidence(PNG_1X1, "/workspace/shot.png"))
    assert payload is not None and payload["type"] == "image_evidence"
    assert "INV-2026-0042" in payload["evidence"] and "read_image" in payload["hint"]
    assert asyncio.run(_image_evidence(b"PK\x03\x04zipdata", "/workspace/a.docx")) is None
    monkeypatch.setattr(svc, "resolve_vision_config", lambda: None)
    assert asyncio.run(_image_evidence(PNG_1X1, "/workspace/shot.png")) is None


def test_bridge_read_image_reads_by_file_id(working_bridge):
    payload = tool_payload(asyncio.run(_bridge_read_image()(file_id="art-1", focus="发票号是多少")))
    assert payload["type"] == "image_evidence" and payload["focus"] == "发票号是多少"
    assert "INV-2026-0042" in payload["evidence"]


def test_bridge_read_image_without_a_vision_model_points_at_the_config(working_bridge, monkeypatch):
    monkeypatch.setattr(svc, "resolve_vision_config", lambda: None)
    assert "模型管理" in tool_payload(asyncio.run(_bridge_read_image()(file_id="art-1")))["error"]


# ── 识图状态事件：模型开口前的那几秒要说清楚在干什么 ──


def _collect(state):
    streaming = StreamingAgent.__new__(StreamingAgent)
    streaming.agent = SimpleNamespace(state=state)

    async def _run():
        return [e async for e in streaming._prepare_vision_evidence(state)]

    return asyncio.run(_run())


def test_emits_running_then_done_around_the_wait(working_bridge, monkeypatch):
    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda st: False)
    state = _state()
    events = _collect(state)

    assert [e[0] for e in events] == ["vision_progress", "vision_progress"]
    start, done = events[0][1], events[1][1]
    assert (
        start["status"] == "running" and start["count"] == 1 and start["names"] == ["invoice.png"]
    )
    assert done["status"] == "done" and done["ok"] is True
    assert "INV-2026-0042" in state.vision_evidence_text


def test_done_reports_failure_without_pretending_success(patch_vision_bridge, monkeypatch):
    patch_vision_bridge(error="boom", artifact_bytes=PNG_1X1)
    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda st: False)
    assert _collect(_state())[-1][1]["ok"] is False


@pytest.mark.parametrize(
    "native,files", [(False, [{"name": "a.txt", "mime_type": "text/plain"}]), (True, IMAGE_FILES)]
)
def test_silent_when_there_is_nothing_to_transcribe(working_bridge, monkeypatch, native, files):
    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda st: native)
    state = _state(uploaded_files=files)
    assert _collect(state) == [] and state.vision_evidence_text == ""


def test_failure_in_pre_pass_still_closes_the_status(monkeypatch):
    def _boom(_st):
        raise RuntimeError("db down")

    monkeypatch.setattr(attachment_hook, "supports_native_images", _boom)
    events = _collect(_state())
    assert len(events) == 1 and events[0][1]["status"] == "done" and events[0][1]["ok"] is False


def test_middleware_uses_precomputed_text_without_calling_the_model(patch_vision_bridge):
    _, calls = patch_vision_bridge([EVIDENCE_JSON], disable_cache=False)
    state = _state(vision_evidence_text="<image-evidence>预先转写好的</image-evidence>")
    asyncio.run(inject_vision_context(state, IMAGE_FILES, "u1"))
    assert calls["n"] == 0, "已有预转写结果却又打了一次视觉模型"
    assert len(state.context) == 1 and "预先转写好的" in state.context[0].content[0].text
