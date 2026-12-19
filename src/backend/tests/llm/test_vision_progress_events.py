"""识图状态事件：模型开口前的那几秒要说清楚在干什么。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from core.llm.context import attachment_hook
from core.llm.runtime.streaming import StreamingAgent
from tests.llm.conftest import PNG_1X1
from tests.orchestration.hook_support import inject_vision_context

EVIDENCE_JSON = json.dumps(
    {
        "summary": "一张图。",
        "ocr": {"full_text": "MARKER-8801", "lines": []},
        "layout": {"regions": []},
        "semantics": {"scene": "测试", "entities": [], "relations": []},
        "visual": {"dominant_colors": [], "notes": []},
        "uncertainty": [],
    },
    ensure_ascii=False,
)
IMAGE_FILES = [{"file_id": "art-1", "name": "shot.png", "mime_type": "image/png"}]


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
    assert start["status"] == "running" and start["count"] == 1 and start["names"] == ["shot.png"]
    assert done["status"] == "done" and done["ok"] is True
    assert "MARKER-8801" in state.vision_evidence_text


def test_done_reports_failure_without_pretending_success(patch_vision_bridge, monkeypatch):
    patch_vision_bridge(error="boom", artifact_bytes=PNG_1X1)
    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda st: False)
    assert _collect(_state())[-1][1]["ok"] is False


def test_silent_when_turn_has_no_images(working_bridge, monkeypatch):
    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda st: False)
    assert _collect(_state(uploaded_files=[{"name": "a.txt", "mime_type": "text/plain"}])) == []


def test_silent_for_natively_multimodal_model(working_bridge, monkeypatch):
    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda st: True)
    state = _state()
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
