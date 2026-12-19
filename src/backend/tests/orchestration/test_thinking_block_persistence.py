"""思考过程与正文分列存储。"""

from __future__ import annotations

import asyncio
import contextlib

import core.agent_runtime.runner as runner
import core.chat.runtime.admission as admission
import core.runs.tasks as tasks
import pytest
from core.chat.constants import MESSAGE_CONTENT_MAX
from core.chat.limits import THINKING_MAX as _THINKING_MAX
from core.chat.limits import TRUNC_NOTE, clamp_message_content, clamp_thinking
from core.db.models import ChatMessage
from tests.orchestration.conftest import start_test_run


async def _run_to_completion(workflow, monkeypatch) -> str:
    monkeypatch.setattr(runner, "astream_chat_workflow", workflow)
    run = await start_test_run(admission)
    worker = tasks.process_state().active_runs.get(run.run_id)
    if worker is not None:
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(worker, timeout=10)
    return run.message_id


def _stored(sessions, message_id: str) -> ChatMessage:
    with sessions() as db:
        return db.get(ChatMessage, message_id)


def _shape(stored: ChatMessage) -> list:
    out = []
    for seg in (stored.extra_data or {}).get("segments") or []:
        if seg["type"] == "text":
            out.append(("text", seg["text"]))
        elif seg["type"] == "thinking":
            out.append(("think", stored.thinking[seg["index"]]["content"]))
        else:
            out.append(("tool", stored.tool_calls[seg["index"]]["tool_id"]))
    return out


def _bash_events(call_id: str, command: str = "ls"):
    return [
        {"type": "tool_call", "tool_name": "bash", "tool_id": call_id, "tool_args": {"command": command}},
        {"type": "tool_result", "tool_id": call_id, "content": "ok"},
    ]


@pytest.mark.asyncio
async def test_reasoning_is_stored_out_of_the_body(chat_run_env, monkeypatch):
    async def multi_round_workflow(**_kwargs):
        for i in range(4):
            yield {"type": "thinking", "delta": f"第{i}轮在想"}
            for ev in _bash_events(f"call-{i}"):
                yield ev
            yield {"type": "ai_message", "delta": f"第{i}轮的正文。"}
        yield {"type": "meta"}

    stored = _stored(chat_run_env, await _run_to_completion(multi_round_workflow, monkeypatch))
    assert stored.content == "".join(f"第{i}轮的正文。" for i in range(4))
    assert [b["content"] for b in stored.thinking] == [f"第{i}轮在想" for i in range(4)]


@pytest.mark.asyncio
async def test_display_order_is_recorded_as_it_streams(chat_run_env, monkeypatch):
    async def multi_round_workflow(**_kwargs):
        for i in range(3):
            yield {"type": "thinking", "delta": f"想{i}"}
            for ev in _bash_events(f"call-{i}"):
                yield ev
            yield {"type": "ai_message", "delta": "正文"}
        yield {"type": "meta"}

    stored = _stored(chat_run_env, await _run_to_completion(multi_round_workflow, monkeypatch))
    assert _shape(stored) == [
        ("think", "想0"), ("tool", "call-0"), ("text", "正文"),
        ("think", "想1"), ("tool", "call-1"), ("text", "正文"),
        ("think", "想2"), ("tool", "call-2"), ("text", "正文"),
    ]


@pytest.mark.asyncio
async def test_steps_between_two_bodies_keep_their_true_order(chat_run_env, monkeypatch):
    async def interleaved_workflow(**_kwargs):
        yield {"type": "thinking", "delta": "先想想"}
        for ev in _bash_events("call-0", "ls"):
            yield ev
        yield {"type": "thinking", "delta": "再想想"}
        for ev in _bash_events("call-1", "pwd"):
            yield ev
        yield {"type": "ai_message", "delta": "答案"}
        yield {"type": "meta"}

    stored = _stored(chat_run_env, await _run_to_completion(interleaved_workflow, monkeypatch))
    assert _shape(stored) == [
        ("think", "先想想"), ("tool", "call-0"), ("think", "再想想"), ("tool", "call-1"), ("text", "答案"),
    ]


@pytest.mark.asyncio
async def test_late_reasoning_tail_merges_into_the_same_round_block(chat_run_env, monkeypatch):
    async def late_tail_workflow(**_kwargs):
        yield {"type": "thinking", "delta": "想好了"}
        yield {"type": "ai_message", "delta": "答案是"}
        yield {"type": "thinking", "delta": "。"}
        yield {"type": "ai_message", "delta": "42"}
        yield {"type": "meta"}

    stored = _stored(chat_run_env, await _run_to_completion(late_tail_workflow, monkeypatch))
    assert stored.content == "答案是42"
    assert stored.thinking == [{"content": "想好了。"}]
    assert _shape(stored) == [("think", "想好了。"), ("text", "答案是42")]


@pytest.mark.asyncio
async def test_runaway_reasoning_no_longer_evicts_the_answer(chat_run_env, monkeypatch):
    async def runaway_workflow(**_kwargs):
        yield {"type": "thinking", "delta": "想" * (MESSAGE_CONTENT_MAX + 5000)}
        for ev in _bash_events("call-0"):
            yield ev
        yield {"type": "ai_message", "delta": "最终答案"}
        yield {"type": "meta"}

    stored = _stored(chat_run_env, await _run_to_completion(runaway_workflow, monkeypatch))
    assert stored.content == "最终答案"
    assert stored.thinking and "想" not in stored.content


def test_thinking_has_its_own_budget_and_keeps_the_latest_rounds():
    blocks = [{"content": "旧" * _THINKING_MAX}, {"content": "新"}]
    kept, _ = clamp_thinking(blocks)
    assert sum(len(b["content"]) for b in kept) <= _THINKING_MAX
    assert kept[-1] == {"content": "新"}


def test_clamping_thinking_keeps_the_segment_indices_pointing_at_the_right_block():
    blocks = [{"content": "旧"}, {"content": "新" * _THINKING_MAX}]
    segments = [
        {"type": "thinking", "index": 0},
        {"type": "text", "text": "答案"},
        {"type": "thinking", "index": 1},
    ]
    kept, kept_segments = clamp_thinking(blocks, segments)
    assert len(kept) == 1 and kept[0]["content"].startswith("新")
    assert kept_segments == [{"type": "text", "text": "答案"}, {"type": "thinking", "index": 0}]


def test_clamp_thinking_passes_small_payloads_through():
    blocks = [{"content": "想"}, {"content": "再想"}]
    assert clamp_thinking(blocks) == (blocks, None)
    assert clamp_thinking([]) == (None, None)
    assert clamp_thinking(None) == (None, None)


def test_clamp_message_content_cuts_plain_text_at_the_limit():
    short = "答案"
    assert clamp_message_content(short) == short
    assert clamp_message_content(None) == ""
    stored = clamp_message_content("字" * (MESSAGE_CONTENT_MAX + 10))
    assert len(stored) == MESSAGE_CONTENT_MAX
    assert stored == "字" * (MESSAGE_CONTENT_MAX - len(TRUNC_NOTE)) + TRUNC_NOTE
