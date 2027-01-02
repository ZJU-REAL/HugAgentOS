"""Hook-injected context is part of the model's own history.

Attachment previews and reasoning reminders enter the live context through hooks, and
the next turn rebuilds history from the stored rows. If a block is missing there, the
request stops matching the one the provider cached, and everything after it is billed
again. These tests pin the live request and the replayed one to the same bytes.
"""

import json
from types import SimpleNamespace

import pytest
from agentscope.message import Msg, TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock
from core.agent.context.messages.history import session_to_msgs
from core.agent.context.model_steps import record_assistant_step, record_tool_result_step
from core.agent.context.tool_media_store import hydrate_rows
from core.agent.loop.hooks.context_hook_adapter import append_hook_context, record_hook_context
from core.chat.compaction.history import normalize_rows
from core.models.chat.factory import ReasoningEchoChatFormatter
from tests.llm.context_test_support import media_db, request_message  # noqa: F401


def _agent(*context):
    return SimpleNamespace(state=SimpleNamespace(context=list(context), pending_model_steps=[]))


async def _inject(agent, content, *, before_input, **overrides):
    item = {
        "content": content,
        "kind": "attachment",
        "origin": "user:uploaded_files",
        "trust": "user",
        "priority": 650,
        "token_budget": 8000,
        **overrides,
    }
    appended = append_hook_context(agent, SimpleNamespace(data={"context_items": [item]}))
    await record_hook_context(agent, appended, before_input=before_input)


def _reply(*blocks):
    return Msg(name="assistant", role="assistant", content=list(blocks))


def _record(agent, *blocks):
    step = record_assistant_step(blocks, provider="deepseek", model="v4", protocol="openai_chat")
    agent.state.pending_model_steps.append(step)


def _answer(agent, text):
    block = TextBlock(type="text", text=text)
    _record(agent, block)
    agent.state.context.append(_reply(block))


def _row(role, content, model_steps=None):
    return SimpleNamespace(role=role, content=content, extra_data={}, model_steps=model_steps)


async def _assert_replays_as_sent(agent, *rows):
    replayed = session_to_msgs(normalize_rows(list(rows)))
    formatter = ReasoningEchoChatFormatter()
    assert await formatter.format(replayed) == await formatter.format(agent.state.context)


@pytest.mark.asyncio
async def test_attachment_turn_replays_to_the_request_the_model_was_sent():
    agent = _agent(
        Msg(name="user", role="user", content=[TextBlock(type="text", text="上一问")]),
        _reply(TextBlock(type="text", text="上一答")),
    )
    # on_reply: the preview is appended before AgentScope adds the user's message.
    await _inject(agent, "[file name]: - sales.csv  (file_id: ua_1)\n| 区域 |", before_input=True)
    agent.state.context.append(request_message(agent.state.context, "按区域汇总"))
    _answer(agent, "汇总完成")
    await _assert_replays_as_sent(
        agent,
        _row("user", "上一问"),
        _row("assistant", "上一答"),
        _row("user", "按区域汇总"),
        _row("assistant", "汇总完成", agent.state.pending_model_steps),
    )


@pytest.mark.asyncio
async def test_reasoning_reminder_replays_between_the_steps_it_was_injected_into():
    agent = _agent(request_message([], "查一下"))
    thinking = ThinkingBlock(type="thinking", thinking="先查")
    call = ToolCallBlock(type="tool_call", id="c1", name="search", input="{}")
    result = ToolResultBlock(type="tool_result", id="c1", name="search", output="结果")
    agent.state.context.append(_reply(thinking, call, result))
    _record(agent, thinking, call)
    agent.state.pending_model_steps.append(record_tool_result_step(result))
    # on_reasoning: the reminder lands after the tool result, before the next model call.
    await _inject(
        agent,
        "<system-reminder>\n剩 1 轮\n</system-reminder>",
        before_input=False,
        kind="reminder",
        origin="harness:iteration_budget",
        trust="system",
    )
    _answer(agent, "答案")
    await _assert_replays_as_sent(
        agent, _row("user", "查一下"), _row("assistant", "答案", agent.state.pending_model_steps)
    )


@pytest.mark.asyncio
async def test_steering_is_not_recorded_twice():
    """A steer already has its own user row; recording the injection would duplicate it."""
    agent = _agent()
    await _inject(agent, "改成表格", before_input=False, kind="steer", origin="user:steer")
    assert agent.state.pending_model_steps == [] and len(agent.state.context) == 1


@pytest.mark.asyncio
async def test_native_image_attachment_is_kept_by_reference_and_restored(media_db):  # noqa: F811
    source = {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}
    image = [{"type": "text", "text": "[图片：a.png]"}, {"type": "data", "source": source}]
    agent = _agent()
    await _inject(agent, image, before_input=True, origin="user:uploaded_images")
    _record(agent, TextBlock(type="text", text="看到了"))

    rows = [_row("user", "这是什么"), _row("assistant", "看到了", agent.state.pending_model_steps)]
    replayed = normalize_rows(rows)
    assert "iVBORw0KGgo=" not in json.dumps([rows[1].model_steps, replayed])
    assert hydrate_rows(replayed)[0]["content"][1]["source"] == source
