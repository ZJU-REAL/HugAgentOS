"""工具返回的媒体：原样送达模型，不落盘；送不出时如实回执，不中断这一轮。

回归一次线上事故：``ReasoningReplayMixin`` 在 MRO 里盖掉了厂商 formatter 的 ``input_types``，
``read_image`` 取回的图在发出前被换成一行「saved locally at: /tmp/xxx.png」，像素丢光，
文件还落在沙箱外，且全程无日志。
"""

import base64
import io
import json
import logging

import pytest
from agentscope.formatter import (
    DashScopeChatFormatter,
    GeminiChatFormatter,
    OllamaChatFormatter,
    OpenAIChatFormatter,
)
from agentscope.formatter import _formatter_base
from agentscope.message import (
    Base64Source,
    DataBlock,
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from core.chat.messages.tool_log import attach_tool_result, upsert_tool_call
from core.models.chat.factory import ReasoningEchoChatFormatter
from core.agent.loop.compacting_agent import msg_to_history_dict
from core.models.chat.responses import ResponsesReplayFormatter
from core.models.providers import vendor_models as vm
from PIL import Image


def png_bytes(color=(200, 30, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(buffer, format="PNG")
    return buffer.getvalue()


def image_block(raw, media_type="image/png"):
    data = base64.b64encode(raw).decode("ascii")
    return DataBlock(source=Base64Source(type="base64", media_type=media_type, data=data))


def image_result(call_id, raw, *, media_type="image/png"):
    output = [TextBlock(text=json.dumps({"type": "image"})), image_block(raw, media_type)]
    return Msg(
        name="assistant",
        role="assistant",
        content=[
            ToolCallBlock(id=call_id, name="read_image", input="{}"),
            ToolResultBlock(id=call_id, name="read_image", output=output),
        ],
    )


def user_message(*blocks):
    return Msg(name="user", role="user", content=[TextBlock(text="看图"), *blocks])


def pixels(data_uri):
    return base64.b64decode(data_uri.split(",", 1)[1])


@pytest.fixture(autouse=True)
def _no_host_files(monkeypatch):
    """格式化过程不得在沙箱外创建任何文件。"""

    def forbidden(*args, **kwargs):
        raise AssertionError("tool media must never be written outside the sandbox")

    monkeypatch.setattr(_formatter_base.tempfile, "NamedTemporaryFile", forbidden)


@pytest.mark.parametrize(
    "ours, upstream",
    [
        (ReasoningEchoChatFormatter, OpenAIChatFormatter),
        (vm.ReplayOpenAIFormatter, OpenAIChatFormatter),
        (vm.ReplayGeminiFormatter, GeminiChatFormatter),
        (vm.ReplayDashScopeFormatter, DashScopeChatFormatter),
        (vm.ReplayOllamaFormatter, OllamaChatFormatter),
    ],
)
def test_replay_mixin_does_not_shadow_vendor_media_capability(ours, upstream):
    """混入 replay mixin 不得改动厂商 formatter 声明的可送媒体类型。"""
    assert ours().input_types == upstream().input_types
    assert "image/*" in ours().supported_input_media_types


@pytest.mark.asyncio
async def test_chat_tool_image_rides_in_a_user_message_after_its_tool_row():
    """Chat 线：图走 AgentScope 的原生做法——紧随 tool 回执的一条 user 消息。"""
    raw = png_bytes()
    convo = [user_message(), image_result("call-1", raw)]
    before = [msg_to_history_dict(m) for m in convo]
    rows = await ReasoningEchoChatFormatter().format(convo)

    tool_index = next(i for i, r in enumerate(rows) if r.get("role") == "tool")
    assert rows[tool_index]["tool_call_id"] == "call-1"
    carrier = rows[tool_index + 1]
    assert carrier["role"] == "user"
    (part,) = carrier["content"]
    assert part["type"] == "image_url" and pixels(part["image_url"]["url"]) == raw
    # 载体只活在请求载荷里：对话历史不变，所以界面上看不到这条消息
    assert [msg_to_history_dict(m) for m in convo] == before


@pytest.mark.asyncio
async def test_responses_tool_images_ride_inside_their_own_function_output():
    """Responses 线：图折回 ``function_call_output``，并发读图各绑自己的 call_id。

    ``detail`` 必填：生产在用的 vLLM 严格校验，工具图或用户上传缺了它，整轮请求 400。
    """
    raws = {"call-a": png_bytes((255, 0, 0)), "call-b": png_bytes((0, 0, 255))}
    results = [image_result(call_id, raw) for call_id, raw in raws.items()]
    upload = user_message(image_block(png_bytes()))
    items = await ResponsesReplayFormatter().format([upload, *results])

    outputs = {i["call_id"]: i["output"] for i in items if i.get("type") == "function_call_output"}
    assert list(outputs) == list(raws)
    for call_id, parts in outputs.items():
        assert [p["type"] for p in parts] == ["input_text", "input_image"]
        assert pixels(parts[1]["image_url"]) == raws[call_id]
    # 没有为了带图而凭空插入的用户回合
    (user,) = [i for i in items if i.get("role") == "user"]
    images = [user["content"][-1], *(parts[1] for parts in outputs.values())]
    assert all(part["type"] == "input_image" and part.get("detail") for part in images), images


@pytest.mark.asyncio
async def test_undeliverable_media_is_reported_without_aborting_the_turn(caplog):
    """线路收不下的媒体：如实回执给模型 + 记 error 日志；同一轮里能送的图照常抵达。"""
    raw = png_bytes()
    bad = image_result("call-bad", png_bytes(), media_type="video/mp4")
    with caplog.at_level(logging.ERROR, logger="core.models.chat.tool_result_media"):
        rows = await ReasoningEchoChatFormatter().format([bad, image_result("call-ok", raw)])

    by_call = {r["tool_call_id"]: r["content"] for r in rows if r.get("role") == "tool"}
    assert set(by_call) == {"call-bad", "call-ok"}
    receipt = by_call["call-bad"]
    assert isinstance(receipt, str)
    for needle in ("media-undeliverable", "video/mp4", "不要据此推断"):
        assert needle in receipt
    assert "saved locally" not in receipt and "/tmp/" not in receipt
    assert any("video/mp4" in r.getMessage() for r in caplog.records)
    (carrier,) = [r for r in rows if r.get("role") == "user"]
    assert [pixels(p["image_url"]["url"]) for p in carrier["content"]] == [raw]


def test_parallel_tool_results_attach_to_their_own_call():
    """并发 read_image：结果按 tool_id 归位，不按名字抢第一条空位。"""
    log = []
    for index in range(3):
        call = {"tool_id": f"call-{index}", "tool_name": "read_image", "tool_args": {"n": index}}
        upsert_tool_call(log, call)
    for index in reversed(range(3)):  # 完成顺序与发起顺序相反
        attach_tool_result(log, f"call-{index}", "read_image", {"n": index})

    assert [(tc["tool_args"]["n"], tc["result"]["n"]) for tc in log] == [(i, i) for i in range(3)]


def test_same_tool_name_never_closes_an_entry_by_name_alone():
    """同名不是身份。没有 id 可比时就单独记一条，耗时留空，不认领任何在跑的调用。"""
    log = []
    upsert_tool_call(log, {"tool_name": "bash", "tool_args": {"command": "ls"}})
    assert attach_tool_result(log, "", "bash", {"stdout": "ok"}) is None
    assert "result" not in log[0]
    assert log[1]["result"] == {"stdout": "ok"}
