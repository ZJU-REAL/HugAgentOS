"""MidTurn compaction: the ReAct step boundary drives the one shared engine.

The step boundary uses the same trigger ratio, replacement shape and persisted
checkpoint as every other phase, instead of AgentScope's separate compressor
whose summary died with the turn.
"""

import sys
from types import SimpleNamespace

import pytest
from agentscope.event import ModelCallEndEvent
from agentscope.message import DataBlock, Msg, TextBlock, ToolCallBlock, ToolResultBlock
from agentscope.model import ChatResponse, ChatUsage
from core.chat.compaction import service as S
from core.harness.registry import compaction as compaction_port
from core.llm.context import compaction as C
from core.llm.runtime.streaming import StreamingAgent
from core.models.constants import IMAGE_TOKEN_RESERVE
from tests.llm.context_test_support import bare_compacting_agent, set_compaction


def _user(text: str) -> Msg:
    return Msg(name="user", content=[TextBlock(type="text", text=text)], role="user")


def _assistant(text: str) -> Msg:
    return Msg(name="agent", content=[TextBlock(type="text", text=text)], role="assistant")


def _named_agent(context):
    """An agent that can also save model output, which appends under its reply id."""
    agent = bare_compacting_agent(context)
    agent.name = "agent"
    agent.model.model = "test"
    agent.state.reply_id = "reply-1"
    agent.state.pending_model_steps = []
    return agent


@pytest.fixture
def engine(monkeypatch):
    """Replace the shared engine; ``engine.replacement`` is what it returns."""
    fake = SimpleNamespace(
        calls=[],
        replacement=[
            {"role": "user", "content": "SUMMARY"},
            {"role": "assistant", "content": [{"type": "text", "text": "recent"}]},
        ],
    )

    async def run(chat_id, history, **kwargs):
        fake.calls.append((chat_id, history))
        return fake.replacement(history) if callable(fake.replacement) else fake.replacement

    monkeypatch.setattr(compaction_port, "run_compaction", run)
    return fake


# ── Token metering ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_image_attachment_costs_a_fixed_reserve_not_its_base64_bytes():
    """Regression: billing base64 as text measured a 7 MB image at 2.4M tokens against a
    105k limit, so the first reasoning step compacted the image away."""
    source = {"type": "base64", "media_type": "image/png", "data": "A" * 9_500_000}
    image = Msg(name="user", role="user", content=[DataBlock(type="data", source=source)])
    measured = await bare_compacting_agent([image], window=128_000)._measure_context_tokens()
    assert measured < IMAGE_TOKEN_RESERVE * 4 < S.resolve_token_limit(128_000, ratio=0.82)


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_assistant", [False, True])
async def test_sdk_save_anchors_usage_after_response_without_counting_it_twice(existing_assistant):
    agent = _named_agent([_user("q")] + ([_assistant("earlier")] if existing_assistant else []))
    response = [TextBlock(text="R" * 4_000), ToolCallBlock(id="t1", name="s", input="{}")]
    agent._save_to_context(response, ChatUsage(time=0, input_tokens=500, output_tokens=1000))
    assert await agent._measure_context_tokens() == 1500

    agent._save_to_context([ToolResultBlock(id="t1", name="s", output="R" * 50_000)])
    assert await agent._measure_context_tokens() > 14_000

    usage = ChatUsage(time=0, input_tokens=16000, output_tokens=10)
    agent._save_to_context([TextBlock(text="done")], usage)
    assert await agent._measure_context_tokens() == 16010, "latest request, not accumulated usage"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["edit", "replace", "remove", "earlier_append", "summary"])
async def test_rewritten_history_invalidates_the_usage_baseline(change):
    agent = bare_compacting_agent([_user("q"), _assistant("answer")])
    agent.observe_context_tokens(500, 20)
    if change == "edit":
        agent.state.context[-1].content[0].text += "new text"
    elif change == "replace":
        agent.state.context[-1] = _assistant("replacement")
    elif change == "remove":
        agent.state.context.pop()
    elif change == "earlier_append":
        agent.state.context[0].content.append(TextBlock(text="new instruction"))
    else:
        agent.state.summary = "new summary"

    assert await agent._measure_context_tokens() == agent._estimate_prompt_tokens()
    assert agent._jx_observation is None


@pytest.mark.asyncio
async def test_actual_sdk_event_order_does_not_double_count_response(monkeypatch):
    agent = _named_agent([_user("q")])

    async def prepare():
        return {}

    async def call(**kwargs):
        async def chunks():
            usage = ChatUsage(time=0, input_tokens=500, output_tokens=1000)
            yield ChatResponse(content=[TextBlock(text="R" * 4000)], usage=usage, is_last=True)

        return chunks()

    monkeypatch.setattr(agent, "_prepare_model_input", prepare)
    monkeypatch.setattr(agent, "_call_model", call)
    streaming = StreamingAgent(agent, mcp_clients=[])
    seen = False
    async for event in agent._reasoning_impl():
        if isinstance(event, ModelCallEndEvent):
            seen = True
            assert len(agent.state.context) == 1
            _ = [item async for item in streaming._map_event(event)]
            assert agent._jx_observation is None, "response has not entered context yet"
    assert seen and len(agent.state.context) == 2
    assert await agent._measure_context_tokens() == 1500


# ── Trigger + replacement ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_over_threshold_installs_summary_then_recent_steps(engine):
    """The summary first, then the recent region verbatim."""
    agent = bare_compacting_agent(
        [_user("第一个问题"), _assistant("很长的回答"), _user("第二个问题")]
    )
    summary_text = C.format_summary_text("已完成第一步")

    def replacement(history):
        _older, recent = C.split_history_for_compaction(history, keep_recent_tokens=5)
        return C.build_compacted_history(summary_text, recent)

    engine.replacement = replacement
    agent.observe_context_tokens(10, 1)
    await agent.compress_context()
    assert engine.calls == [], "below the threshold"

    agent.observe_context_tokens(900, 10)
    await agent.compress_context()
    [(chat_id, history)] = engine.calls
    assert chat_id == "chat-1"
    assert [row["role"] for row in history] == ["user", "assistant", "user"]
    texts = [m.get_text_content() for m in agent.state.context]
    assert texts == [summary_text, "第二个问题"]
    # The summary sits where the summarized region was, not in state.summary.
    assert agent.state.summary == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "append_block", "edit_block", "replace", "summary"])
async def test_compacts_again_only_after_the_content_changed(engine, change):
    """An unshrinkable context must not burn a summary per step; new content still can."""
    agent = bare_compacting_agent([_user("q"), _assistant("answer")])
    agent.observe_context_tokens(900, 10)
    await agent.compress_context()
    assert len(engine.calls) == 1
    if change == "append_block":
        result = ToolResultBlock(id="t1", name="s", output="R" * 50_000)
        agent.state.context[-1].content.append(result)
    elif change == "edit_block":
        agent.state.context[-1].content[0].text += "R" * 50_000
    elif change == "replace":
        agent.state.context[-1] = _assistant("R" * 50_000)
    elif change == "summary":
        agent.state.summary = "R" * 50_000
    assert len(agent.state.context) == 2
    agent.observe_context_tokens(900, 10)
    await agent.compress_context()
    assert len(engine.calls) == (1 if change == "none" else 2)


@pytest.mark.asyncio
async def test_offloaded_path_is_appended_to_the_summary(engine):
    archived = []

    class Offloader:
        async def offload_context(self, session_id, msgs):
            archived.extend(msgs)
            return "/workspace/.offload/ctx-1.json"

    agent = bare_compacting_agent([_user("q"), _assistant("a")], offloader=Offloader())
    agent.observe_context_tokens(900, 10)
    await agent.compress_context()

    assert len(archived) == 2
    head, tail = (message.get_text_content() for message in agent.state.context)
    assert head.startswith("SUMMARY") and "/workspace/.offload/ctx-1.json" in head
    assert tail == "recent", "the verbatim tail is not touched by the reminder"


@pytest.mark.asyncio
async def test_no_chat_id_still_compacts_without_checkpoint(engine, monkeypatch):
    """Sub-agents and plan mode have no persisted session; they still compact."""
    agent = bare_compacting_agent([_user("q"), _assistant("a")], chat_id="")
    agent.observe_context_tokens(900, 10)
    set_compaction(monkeypatch, keep_recent_tokens=0)
    summarized = []

    async def summarize(history, *, timeout):
        summarized.extend(history)
        return "摘要正文"

    monkeypatch.setattr("core.chat.compaction.summary._summarize", summarize)
    await agent.compress_context()

    assert engine.calls == [] and len(summarized) == 2
    assert C.is_summary_message(agent.state.context[-1].get_text_content())


# ── One trigger ratio ────────────────────────────────────────────────────────


@pytest.mark.parametrize("console,expected", [("0.7", 0.7), ("0.99", 0.8)])
def test_trigger_ratio_prefers_a_valid_console_value(monkeypatch, console, expected):
    set_compaction(monkeypatch, trigger_ratio=0.8)
    monkeypatch.setattr(S, "_RATIO_MEMO", None)
    service = SimpleNamespace(get={"chat.compress_in_turn_ratio": console}.get)
    module = SimpleNamespace(
        SystemConfigService=SimpleNamespace(get_instance=lambda: service),
    )
    monkeypatch.setitem(sys.modules, "core.config.store.system_config", module)
    assert S.resolve_trigger_ratio() == expected


def test_token_limit_is_pure_and_takes_the_ratio_from_its_caller(monkeypatch):
    """No DB read here: this runs at every step boundary and on the pre-turn fast path."""
    set_compaction(monkeypatch, token_limit=0, trigger_ratio=0.8)
    monkeypatch.setattr(
        S, "resolve_trigger_ratio", lambda: pytest.fail("must not read the console ratio")
    )
    assert S.resolve_token_limit(200_000, ratio=0.75) == 150_000
    assert S.resolve_token_limit(200_000) == 160_000
    assert S.resolve_token_limit(None) is None
