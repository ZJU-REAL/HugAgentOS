"""每个思考档位在两条线路上都能建出模型，并把档位传达到线上。

产品的档位名（fast/turbo/medium/high/max）不是 Responses 的 ``reasoning.effort`` 枚举：曾经把
``max`` 直接塞进去，模型在构造阶段就抛校验错误，用户看到「这一档切不了」。
"""

from __future__ import annotations

import pytest

from core.models.chat.factory import build_model_for_mode
from core.models.config import ResolvedModelConfig
from core.models.chat.responses import native_reasoning_effort


def _build(protocol: str, mode: str | None):
    cfg = ResolvedModelConfig(
        base_url="http://model.test/v1",
        api_key="k",
        model_name="test-model",
        context_length=65536,
        provider="openai_compatible",
        extra={"api_protocol": protocol, "supports_reasoning_effort": True},
    )
    return build_model_for_mode(cfg, mode=mode, stream=True)


@pytest.mark.parametrize(
    "mode,effort",
    # DeepSeek 的 Responses 端点只看 effort、不读模板参数，少发一次就是静默降级成不思考。
    [("fast", None), ("turbo", None), ("medium", "medium"), ("high", "high"), ("max", "xhigh")],
)
def test_every_mode_reaches_both_wires(monkeypatch, mode, effort):
    monkeypatch.setattr(
        "core.models.context_window.resolve_model_context_window", lambda name: 65536
    )
    responses, chat = _build("responses", mode), _build("chat_completions", mode)

    assert responses._reasoning_effort == effort
    template = responses._extra_body["chat_template_kwargs"]
    assert template == chat._extra_body["chat_template_kwargs"]
    assert (template == {"enable_thinking": False}) is (effort is None)
    assert _build("responses", None) and _build("chat_completions", None)


def test_a_value_the_upstream_would_reject_is_not_sent():
    assert native_reasoning_effort("definitely-not-a-real-effort") is None
    assert native_reasoning_effort(None) is None
