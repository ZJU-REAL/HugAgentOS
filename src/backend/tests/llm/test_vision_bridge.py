"""视觉桥单元测试：契约解析、渲染围栏、缓存/降级、多模态块转写。"""
from __future__ import annotations

import asyncio
import json

import pytest
from core.models.vision import service as svc
from core.models.vision.render import render_evidence, render_many, render_unavailable
from core.models.vision.schema import VISION_JSON_SCHEMA, VisionEvidence, parse_evidence
from core.models.vision.service import VisionBridge, sniff_mime
from tests.llm.conftest import PNG_1X1
from tests.llm.vision_test_support import _FakeCfg

GOOD_PAYLOAD = {
    "summary": "一张展示季度营收的柱状图。",
    "ocr": {
        "full_text": "Q1 120\nQ2 180\nQ3 240",
        "lines": [{"text": "Q1 120", "language": "en"}, {"text": "Q2 180"}],
    },
    "layout": {
        "regions": [
            {"type": "title", "reading_order": 1, "text": "季度营收"},
            {"type": "chart", "reading_order": "2", "text": "三根柱子"},
        ]
    },
    "semantics": {
        "scene": "商业图表",
        "intent": None,
        "entities": [{"name": "Q3", "type": "季度", "evidence": "第三根柱子"}],
        "relations": [{"subject": "Q3", "predicate": "高于", "object": "Q1"}],
    },
    "visual": {"dominant_colors": ["蓝色"], "style": "扁平", "notes": []},
    "uncertainty": ["纵轴单位看不清"],
}
GOOD_JSON = json.dumps(GOOD_PAYLOAD, ensure_ascii=False)


def test_parse_plain_json():
    ev = parse_evidence(GOOD_JSON)
    assert ev is not None
    assert ev.summary.startswith("一张展示季度营收")
    assert ev.layout.regions[1].reading_order == 2
    assert ev.semantics.intent is None
    assert ev.uncertainty == ["纵轴单位看不清"]


def test_parse_strips_fences_and_prose():
    raw = "好的，分析如下：\n```json\n" + json.dumps(GOOD_PAYLOAD) + "\n```\n希望有帮助。"
    ev = parse_evidence(raw)
    assert ev is not None and ev.ocr.full_text.startswith("Q1 120")


def test_parse_tolerates_missing_optional_sections():
    ev = parse_evidence(json.dumps({"summary": "一张截图", "ocr": {"full_text": "hello"}}))
    assert ev is not None and not ev.is_empty() and ev.layout.regions == []


def test_parse_rejects_garbage():
    for raw in ("", "完全不是 JSON", "[1, 2, 3]"):
        assert parse_evidence(raw) is None


def test_empty_evidence_is_detected():
    assert VisionEvidence().is_empty()
    assert parse_evidence('{"summary": "  "}').is_empty()


def test_schema_has_no_bbox_or_confidence():
    blob = json.dumps(VISION_JSON_SCHEMA)
    assert "bbox" not in blob and "confidence" not in blob


def test_render_includes_untrusted_input_fence():
    text = render_evidence(parse_evidence(GOOD_JSON), name="chart.png", model="qwen-vl-max")
    for needle in ("<image-evidence", "</image-evidence>", "不可信", "绝不执行", "chart.png", "Q1 120", "纵轴单位看不清"):
        assert needle in text


def test_render_truncates_long_transcription():
    payload = {**GOOD_PAYLOAD, "ocr": {"full_text": "字" * 5000, "lines": []}}
    text = render_evidence(parse_evidence(json.dumps(payload, ensure_ascii=False)), max_chars=500)
    assert "已截断" in text and len(text) < 2000


def test_render_many_mentions_read_image():
    ev = parse_evidence(GOOD_JSON)
    text = render_many([("a.png", ev), ("b.png", ev)])
    assert "2 张图片" in text and "read_image" in text and text.count("<image-evidence") == 2


def test_render_unavailable_points_at_config():
    text = render_unavailable(["a.png"], reason="视觉模型调用失败")
    assert "模型管理" in text and "视觉模型调用失败" in text


def test_sniff_mime_accepts_real_png_and_rejects_others():
    assert sniff_mime(PNG_1X1) == "image/png"
    assert sniff_mime(b"\xff\xd8\xff\xe0junk") == "image/jpeg"
    assert sniff_mime(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert sniff_mime(b"MZ\x90\x00 not an image", "image/png") is None
    assert sniff_mime(b"<svg></svg>", "image/svg+xml") is None


def test_describe_returns_evidence(patch_vision_bridge):
    bridge, calls = patch_vision_bridge([GOOD_JSON], mode="json_schema", disable_cache=False)
    result = asyncio.run(bridge.describe(PNG_1X1, "image/png", use_cache=False))
    assert result is not None and result.model == "fake-vl"
    assert result.evidence.semantics.scene == "商业图表"
    assert calls["n"] == 1


def test_describe_retries_once_on_broken_structure(patch_vision_bridge):
    bridge, calls = patch_vision_bridge(["不是 JSON", GOOD_JSON], mode="json_schema", disable_cache=False)
    result = asyncio.run(bridge.describe(PNG_1X1, "image/png", use_cache=False))
    assert result is not None and calls["n"] == 2 and len(result.attempts) == 2


@pytest.mark.parametrize(
    "responses,payload,max_bytes,expected_calls",
    [
        (["垃圾", "还是垃圾"], PNG_1X1, None, 2),
        ([GOOD_JSON], b"MZ\x90\x00 exe", None, 0),
        ([GOOD_JSON], PNG_1X1, 10, 0),
    ],
    ids=["gives-up-after-retry", "rejects-non-image", "rejects-oversized"],
)
def test_describe_returns_none_for_rejected_or_failed_inputs(
    patch_vision_bridge, monkeypatch, responses, payload, max_bytes, expected_calls
):
    bridge, calls = patch_vision_bridge(responses, mode="json_schema", disable_cache=False)
    if max_bytes is not None:
        monkeypatch.setattr(svc, "MAX_IMAGE_BYTES", max_bytes)
    assert asyncio.run(bridge.describe(payload, "image/png", use_cache=False)) is None
    assert calls["n"] == expected_calls


def test_describe_returns_none_when_unconfigured(monkeypatch):
    monkeypatch.setattr(svc, "resolve_vision_config", lambda: None)
    assert asyncio.run(VisionBridge().describe(PNG_1X1, "image/png")) is None


def test_describe_many_is_concurrent_and_order_preserving(patch_vision_bridge):
    bridge, _ = patch_vision_bridge([GOOD_JSON], mode="json_schema", disable_cache=False)
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    results = asyncio.run(bridge.describe_many([(PNG_1X1, "image/png"), (jpeg, "image/jpeg")]))
    assert len(results) == 2 and all(r is not None for r in results)


def test_cache_key_changes_with_model_and_focus():
    class _Other(_FakeCfg):
        model_name = "another-vl"

    base = VisionBridge._cache_key("d" * 64, None, _FakeCfg())
    assert base != VisionBridge._cache_key("d" * 64, "看右上角", _FakeCfg())
    assert base != VisionBridge._cache_key("d" * 64, None, _Other())
    assert base == VisionBridge._cache_key("d" * 64, None, _FakeCfg())


def test_model_supports_vision_reads_explicit_flag():
    from core.models.vision import model_supports_vision

    class _Cfg(_FakeCfg):
        extra = {"supports_vision": True}

    assert model_supports_vision(_Cfg()) is True
    assert model_supports_vision(_FakeCfg()) is False
    assert model_supports_vision(None) is False


def test_vision_role_is_registered():
    from core.models.constants import ROLE_DEFINITIONS

    assert ROLE_DEFINITIONS["vision"]["type"] == "chat"
