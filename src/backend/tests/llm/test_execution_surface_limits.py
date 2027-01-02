"""Requests that do not fit the window are refused or trimmed whole, never mangled."""

import json

import pytest
from agentscope.message import UserMsg
from agentscope.tool import FunctionTool, ToolChunk
from core.agent.context.additions import attachment_hook
from core.agent.context.budget.admission import ContextBudgetExceeded
from core.agent.context.messages.history import session_to_msgs
from core.agent.loop.manifest_agent import ManifestBoundAgent
from core.agent.loop.state import AgentRuntimeState
from core.agent.loop.toolkit import OntologyFilteredToolkit
from core.models.constants import IMAGE_TOKEN_RESERVE
from tests.llm.conftest import CaptureModel
from tests.llm.context_test_support import request_message
from tests.orchestration.hook_support import make_adapter


@pytest.mark.asyncio
async def test_public_reply_does_not_invent_message_budget_when_window_is_consumed():
    def oversized_tool() -> ToolChunk:
        """A deliberately oversized schema reserve."""
        return ToolChunk(content=[])

    model = CaptureModel(context_size=5)
    tool = FunctionTool(oversized_tool, description="schema" * 200)
    agent = ManifestBoundAgent(
        name="zero-budget-test",
        system_prompt="rules",
        model=model,
        toolkit=OntologyFilteredToolkit(tools=[tool]),
    )
    with pytest.raises(ContextBudgetExceeded):
        await agent.reply(UserMsg(name="user", content="current"))
    assert model.calls == []
    assert agent.request_context_manifest["total_budget"] == 0
    assert agent.request_context_manifest["budget_details"]["message_budget"] == 0


@pytest.mark.asyncio
async def test_public_multimodal_request_keeps_or_drops_each_image_whole(monkeypatch):
    files = attachment_hook.file_context
    monkeypatch.setattr(files, "build_file_context", lambda _files: "TEXT-FILE-EVIDENCE")
    monkeypatch.setattr(attachment_hook, "supports_native_images", lambda state: True)
    monkeypatch.setattr(
        files, "fetch_image_base64", lambda file, user_id=None: ("A" * 4_000, "image/png")
    )
    # Room for one image reserve and the surrounding text, never for two.
    model = CaptureModel(context_size=IMAGE_TOKEN_RESERVE + 376)
    agent = ManifestBoundAgent(
        name="image-budget-test",
        system_prompt="rules",
        model=model,
        toolkit=OntologyFilteredToolkit(),
        middlewares=[make_adapter(attachment_hook.attachment_context_hook())],
        state=AgentRuntimeState(
            uploaded_files=[
                {"file_id": "doc", "name": "notes.txt", "mime_type": "text/plain"},
                {"file_id": "one", "name": "one.png", "mime_type": "image/png"},
                {"file_id": "two", "name": "two.png", "mime_type": "image/png"},
            ],
            historical_files=[],
            user_id="user-1",
        ),
    )
    history = [{"role": "user", "content": "older question"}]
    agent.state.context.extend(session_to_msgs(history))
    await agent.reply(request_message(agent.state.context, "inspect the images"))

    messages = model.calls[0]["messages"]
    blocks = [
        block if isinstance(block, dict) else block.model_dump(mode="json")
        for message in messages
        for block in message.content
    ]
    [image] = [block for block in blocks if block["type"] == "data"]
    assert image["source"]["data"] == "A" * 4_000
    assert '\\"type\\":' not in json.dumps(blocks), "an image must not degrade to JSON text"
    texts = [message.get_text_content() or "" for message in messages]
    assert texts[-1] == "inspect the images"
    assert any("TEXT-FILE-EVIDENCE" in text for text in texts[:-1])
    manifest = agent.request_context_manifest
    entries = [*manifest["included"], *manifest["excluded"]]
    actions = [entry["action"] for entry in entries if entry["kind"] == "attachment"]
    # File evidence, the image prefix and two atomic images.
    assert len(actions) == 4 and actions.count("excluded") == 1
