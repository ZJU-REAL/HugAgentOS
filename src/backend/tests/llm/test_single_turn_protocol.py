"""追问、标题、分类等辅助调用走端点真正说的那条协议。

桌面网关按 ``extra_config.api_protocol`` 决定上游路径；两边不一致就整条 404，追问和标题静默失效。
"""

from __future__ import annotations

import pytest

from core.models.completions.single_turn import Endpoint, build_request, parse_response, turns

RESPONSES = Endpoint(
    base_url="https://gw.example/api/v1/desktop/capability/gateway/models/p1",
    api_key="sk-x",
    model_name="m",
    api_protocol="responses",
)
CHAT = Endpoint(base_url="https://gw.example/v1", api_key="sk-x", model_name="m", api_protocol="chat_completions")


HISTORY = [*turns("问题", "你是助手"), {"role": "assistant", "content": "b"}]


def test_responses_endpoint_is_called_on_the_responses_path():
    url, _, body = build_request(RESPONSES, HISTORY, temperature=0.5, max_tokens=512)

    assert url.endswith("/responses")
    assert body["max_output_tokens"] == 512
    assert "messages" not in body and "max_tokens" not in body
    assert {item["type"] for item in body["input"]} == {"message"}
    # 历史里的助手发言在这条线上是输出块，类型与输入侧不同。
    kinds = [item["content"][0]["type"] for item in body["input"]]
    assert kinds == ["input_text"] * (len(kinds) - 1) + ["output_text"]


def test_chat_endpoint_is_called_on_the_chat_path():
    url, _, body = build_request(CHAT, HISTORY, temperature=0.5, max_tokens=512)

    assert url.endswith("/chat/completions")
    assert body["messages"][0] == {"role": "system", "content": "你是助手"}
    assert body["max_tokens"] == 512
    assert "input" not in body


def test_an_unprobed_endpoint_follows_the_platform_default():
    assert Endpoint(base_url="https://x/v1", api_key="k", model_name="m").speaks_responses is True


@pytest.mark.parametrize(
    "endpoint,payload",
    [
        (
            RESPONSES,
            {
                "output": [
                    {"type": "reasoning", "content": [{"type": "reasoning_text", "text": "想"}]},
                    {"type": "message", "content": [{"type": "output_text", "text": "答案"}]},
                ],
                "usage": {"input_tokens": 8, "output_tokens": 3},
            },
        ),
        (
            CHAT,
            {
                "choices": [{"message": {"reasoning_content": "推", "content": "答案"}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 3},
            },
        ),
    ],
)
def test_both_lines_yield_the_answer_without_thinking_and_the_usage(endpoint, payload):
    result = parse_response(endpoint, payload)

    assert result.text == "答案"
    assert result.usage["prompt_tokens"] == 8
    assert result.usage["completion_tokens"] == 3
