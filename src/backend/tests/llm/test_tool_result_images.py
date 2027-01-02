"""Tool images survive the real ReAct loop and provider message formatting."""

import base64
import io
import json
import random

import pytest
from agentscope.agent import ContextConfig
from agentscope.message import (
    Base64Source,
    DataBlock,
    Msg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    URLSource,
    UserMsg,
)
from agentscope.model import ChatResponse
from agentscope.tool import Toolkit
from agentscope.tool._response import ToolChunk
from core.agent.assembly.tools.definitions import ToolAssembly, function_tool
from core.agent.context import compaction as C
from core.agent.context.budget.estimation import estimate_history_tokens
from core.agent.context.offloader import SandboxOffloader
from core.agent.loop.compacting_agent import CompactingAgent
from core.agent.tools.files.read_image_tool import register_read_image
from core.agent.tools.workspace_access import WorkspaceAccess
from core.models.chat.factory import OpenAICompatChatModel, ReasoningEchoChatFormatter
from core.models.constants import IMAGE_TOKEN_RESERVE
from PIL import Image
from tests.llm.context_test_support import set_compaction


class CaptureModel(OpenAICompatChatModel):
    model = "image-regression"
    context_size = 128_000

    def __init__(self, tool_name="read_image", arguments=None):
        self.calls = []
        self.tool_name = tool_name
        self.arguments = (
            arguments if arguments is not None else {"file_path": "/workspace/screenshot.png"}
        )
        # Constructed exactly like production (chat_models.OpenAICompatChatModel):
        # no input_types override. Passing one here is what used to hide the fact
        # that the shipped default had been shadowed down to text-only.
        self.formatter = ReasoningEchoChatFormatter()

    async def __call__(self, messages, tools=None, **kwargs):
        self.calls.append(await self.formatter.format(messages))
        content = (
            [ToolCallBlock(id="image-call", name=self.tool_name, input=json.dumps(self.arguments))]
            if len(self.calls) == 1
            else [TextBlock(text="done")]
        )
        return ChatResponse(content=content, is_last=True)


class MemoryStorage:
    def __init__(self):
        self.files = {}

    async def put_file(self, session, path, data, user_id=None):
        self.files[path] = data


def _png(size):
    image = Image.frombytes("RGB", (size, size), random.Random(1).randbytes(size * size * 3))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def run_tool(collector, model, *, streaming=False):
    storage = MemoryStorage()
    agent = CompactingAgent(
        name="reviewer" if streaming else "main",
        system_prompt="Inspect the image.",
        model=model,
        toolkit=Toolkit(tools=list(collector)),
        context_config=ContextConfig(tool_result_limit=20_000),
        offloader=SandboxOffloader(storage, "shared-workspace"),
    )
    agent._jx_trigger_ratio = 0.8
    prompt = UserMsg(name="user", content="Inspect the screenshot.")
    if streaming:
        async for _ in agent.reply_stream(prompt):
            pass
    else:
        await agent.reply(prompt)
    assert len(model.calls) == 2
    return model.calls[1], storage.files


def wire_images(messages):
    return [
        block["image_url"]["url"]
        for message in messages
        if isinstance(message.get("content"), list)
        for block in message["content"]
        if block.get("type") == "image_url"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["", "log entry " * 15_000, '"\n截图' * 30_000],
    ids=["images-only", "long-text", "escaped-unicode"],
)
async def test_mixed_result_preserves_images_and_offloads_only_long_text(text):
    encoded = base64.b64encode(_png(200)).decode("ascii")
    image = DataBlock(source=Base64Source(media_type="image/png", data=encoded))
    remote = DataBlock(
        source=URLSource(media_type="image/png", url="https://example.test/shot.png")
    )

    async def screenshots():
        """Read screenshots with optional diagnostic output."""
        return ToolChunk(content=[image, TextBlock(text=text), remote] if text else [image, remote])

    collector = ToolAssembly()
    collector.append(function_tool(screenshots))
    messages, files = await run_tool(collector, CaptureModel("screenshots", {}))
    assert wire_images(messages) == [
        "data:image/png;base64," + encoded,
        "https://example.test/shot.png",
    ]
    if text:
        assert len(files) == 1
        saved = next(iter(files.values())).decode("utf-8")
        assert saved == text
        assert encoded not in saved
        assert "https://example.test/shot.png" not in saved
        assert text not in json.dumps(messages, ensure_ascii=False)
    else:
        assert files == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True], ids=["main-reply", "child-stream"])
@pytest.mark.parametrize("compaction_enabled", [False, True])
async def test_large_image_reaches_the_model_without_offload_or_false_compaction(
    monkeypatch, streaming, compaction_enabled
):
    png = _png(512)
    assert len(base64.b64encode(png)) // 4 > CaptureModel.context_size

    async def unexpected_summary(*args, **kwargs):
        raise AssertionError("Image bytes must not trigger text compaction")

    async def read_bytes(*args, **kwargs):
        return png

    set_compaction(monkeypatch, enabled=compaction_enabled)
    monkeypatch.setattr("core.chat.compaction.summary.summarize", unexpected_summary)
    monkeypatch.setattr("core.agent.tools.files.read_image_tool._image_at", read_bytes)
    collector = ToolAssembly()
    register_read_image(
        collector, WorkspaceAccess(chat_id="shared-workspace", user_id="u1"), vision_mode="native"
    )
    messages, files = await run_tool(collector, CaptureModel(), streaming=streaming)

    [image] = wire_images(messages)
    assert base64.b64decode(image.split(",", 1)[1]) == png
    assert "<<<TRUNCATED>>>" not in json.dumps(messages)
    assert files == {}


def test_history_estimate_and_summary_do_not_treat_image_as_text():
    source = {"type": "base64", "media_type": "image/png", "data": "A" * 800_000}
    output = [
        {"type": "text", "text": "Screenshot metadata"},
        {"type": "data", "name": "/workspace/shot.png", "source": source},
    ]
    call = {"id": "shot", "name": "read_image"}
    blocks = [
        {"type": "tool_call", **call, "input": "{}"},
        {"type": "tool_result", **call, "output": output},
    ]
    history = [
        {"role": "user", "content": "Inspect the screenshot"},
        {"role": "assistant", "content": blocks},
    ]
    measured = estimate_history_tokens(history)
    assert IMAGE_TOKEN_RESERVE <= measured < IMAGE_TOKEN_RESERVE + 1_000
    older, recent = C.split_history_for_compaction(history, keep_recent_tokens=20_000)
    assert older == [] and source["data"] in json.dumps(recent)
    rendered = C.render_content_for_summary(blocks)
    assert "/workspace/shot.png" in rendered and "Screenshot metadata" in rendered
    assert source["data"] not in rendered


def jx_chat_model_classes() -> list[type]:
    """Every chat model this repo defines, discovered rather than listed.

    A hand-maintained tuple is how the gap this test guards got in: the failover
    facade was written without the image reserve and no list mentioned it. Import
    the model modules, then walk the SDK base's subclasses so a new model class
    is covered the day it is written.
    """
    import importlib

    from agentscope.model import ChatModelBase

    for module in (
        "core.models.chat.factory",
        "core.models.failover",
        "core.models.providers.vendor_models",
        "core.models.chat.responses",
    ):
        importlib.import_module(module)

    seen: list[type] = []

    def walk(cls: type) -> None:
        for sub in cls.__subclasses__():
            if sub.__module__.startswith("core.models") and sub not in seen:
                seen.append(sub)
            walk(sub)

    walk(ChatModelBase)
    return seen


@pytest.mark.asyncio
async def test_all_provider_estimators_reserve_images_without_mutating_messages():
    image = DataBlock(source=Base64Source(media_type="image/png", data="A" * 800_000))
    result = ToolResultBlock(id="shot", name="read_image", output=[image])
    messages = [
        Msg(name="user", role="user", content=[TextBlock(text="inspect"), image]),
        Msg(name="agent", role="assistant", content=[result]),
    ]
    before = [message.model_dump() for message in messages]
    model_types = jx_chat_model_classes()
    assert model_types, "no repo model classes discovered"
    for model_type in model_types:
        model = object.__new__(model_type)
        estimate = await model.count_tokens(messages=messages, tools=[])
        floor = 2 * IMAGE_TOKEN_RESERVE
        assert floor <= estimate < floor + 52, model_type.__name__
    assert [message.model_dump() for message in messages] == before
