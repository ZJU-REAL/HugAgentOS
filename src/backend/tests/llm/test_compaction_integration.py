"""Cross-turn context compaction against a real SQLite chat."""

import asyncio
import json
from contextlib import nullcontext
from datetime import timezone
from types import SimpleNamespace

import pytest
from core.agent.context import compaction as C
from core.agent.context.budget import estimation
from core.agent.context.model_steps import record_assistant_step, record_tool_result_step
from core.chat.compaction import service as S
from core.chat.compaction import summary
from core.chat.compaction.usage_projection import get_chat_context_state
from core.chat.service import ChatService
from core.foundation.db.models import ChatSession
from core.models.completions.endpoint import Endpoint
from tests.db_support import share_factory
from tests.llm.context_test_support import set_compaction
from tests.run_support import add_checkpoint

CHAT_ID = "chat_compact_test"
ORIGIN = {"provider": "p", "model": "m", "protocol": "openai_chat"}


@pytest.fixture
def svc(db_session, monkeypatch):
    db_session.add(ChatSession(chat_id=CHAT_ID, user_id="u1", title="t"))
    db_session.commit()
    share_factory(monkeypatch, lambda: nullcontext(db_session))
    return ChatService(db_session)


def _add(svc, message_id, text, *, tool_output=None):
    """A user row (``u…``) or an assistant row (``a…``), optionally with one tool call."""
    row = {"message_id": message_id, "chat_id": CHAT_ID, "role": "user", "content": text}
    if message_id.startswith("a"):
        steps = []
        if tool_output is not None:
            call = {"type": "tool_call", "id": message_id, "name": "web_fetch", "input": "{}"}
            result = {"type": "tool_result", "id": message_id, "name": "web_fetch"}
            steps = [
                record_assistant_step([call], **ORIGIN),
                record_tool_result_step({**result, "output": tool_output, "state": "success"}),
            ]
        steps.append(record_assistant_step([{"type": "text", "text": text}], **ORIGIN))
        row.update(role="assistant", model_steps=steps)
    return svc.message_repo.create(row)


def _checkpoint(svc, content):
    return add_checkpoint(
        svc,
        CHAT_ID,
        summary_text=C.format_summary_text("s"),
        replacement_history=[{"role": "user", "content": content}],
    )


def _patch_summary(monkeypatch, text):
    async def summarize(history, *, timeout):
        if text is None:
            raise AssertionError("the summary model must not be called")
        return text

    monkeypatch.setattr(summary, "summarize", summarize)


def test_full_cycle_commits_when_the_hook_bus_is_active(svc, monkeypatch):
    """Full tool results replay until compaction; afterwards only the summary carries them.

    A run_id activates the HookBus, which freezes the payloads it hands back. Without a
    recursive thaw the checkpoint write died with "mappingproxy is not JSON serializable",
    which was swallowed: compaction silently never published.
    """
    _add(svc, "u1", "查 nbacheng")
    _add(svc, "a1", "已插入 nbacheng", tool_output="详情" * 4000)
    _add(svc, "u2", "查 dromara")
    _add(svc, "a2", "已插入 dromara", tool_output="项目" * 4000)
    before = json.dumps(S.load_history(svc, CHAT_ID), ensure_ascii=False)
    assert "详情" * 4000 in before and "项目" * 4000 in before

    set_compaction(monkeypatch, keep_recent_tokens=0)
    _patch_summary(monkeypatch, "关键数据：nbacheng粉丝219")
    assert asyncio.run(S.run_post_turn_compaction(CHAT_ID, run_id="run_hooked_1")) is True

    checkpoint = svc.get_latest_compaction_checkpoint(CHAT_ID)
    assert C.is_summary_message(checkpoint.content)
    json.dumps(checkpoint.extra_data)
    assert all(type(row) is dict for row in checkpoint.extra_data["replacement_history"])

    _add(svc, "u3", "列出所有记录")
    texts = [C._message_text(row["content"]) for row in S.load_history(svc, CHAT_ID)]
    assert "详情详情" not in str(texts) and "已插入" not in str(texts)
    assert C.is_summary_message(texts[0]) and "nbacheng粉丝219" in texts[0]
    assert texts[-1] == "列出所有记录"


def test_checkpoint_excluded_from_user_facing_list(svc):
    _add(svc, "u1", "hi")
    _add(svc, "a1", "hello")
    _checkpoint(svc, "s")
    messages, total = svc.message_repo.list_by_chat(CHAT_ID)
    assert [m.role for m in messages] == ["user", "assistant"] and total == 2


def test_disabled_falls_back_to_full_replay(svc, monkeypatch):
    set_compaction(monkeypatch, enabled=False)
    _add(svc, "a1", "a1")
    _checkpoint(svc, "SHOULD_NOT_APPEAR")
    history = str(S.load_history(svc, CHAT_ID))
    assert "SHOULD_NOT_APPEAR" not in history and "a1" in history


def test_context_state_uses_compacted_baseline_and_visible_boundary(svc):
    _add(svc, "u1", "第一轮问题")
    covered = _add(svc, "a1", "第一轮回答")
    checkpoint = _checkpoint(svc, "第一轮摘要")
    _add(svc, "u2", "压缩后的新问题")

    state = get_chat_context_state(svc, CHAT_ID)["context_compaction"]
    state.pop("context_usage", None)
    assert state == {
        "checkpoint_id": checkpoint.message_id,
        "checkpoint_created_at": checkpoint.created_at.replace(tzinfo=timezone.utc).isoformat(),
        "covered_through_message_id": covered.message_id,
        "covered_through_chat_seq": covered.chat_seq,
        "covered_message_count": 2,
        "replacement_tokens": estimation.estimate_history_tokens(
            [{"role": "user", "content": "第一轮摘要"}]
        ),
    }


@pytest.mark.parametrize(
    "chat_id,history",
    [("chat_x", [{"role": "user", "content": "短问题"}]), (None, [{}]), ("c", [])],
)
def test_pre_turn_compaction_fast_path_no_llm(monkeypatch, chat_id, history):
    """No determinable threshold, chat or history: never delays the first token."""
    _patch_summary(monkeypatch, None)
    out, compacted = asyncio.run(
        S.maybe_run_pre_turn_compaction(chat_id, history, model_name="unknown-model")
    )
    assert compacted is False and out is history


@pytest.mark.parametrize("keep_recent_tokens", [10, 0], ids=["kept-in-tail", "summarized-away"])
def test_pre_turn_in_turn_view_keeps_current_user_last(svc, monkeypatch, keep_recent_tokens):
    """The last user message is this turn's input; the summary must not take its place."""
    _add(svc, "u1", "旧问题" * 100)
    _add(svc, "a1", "旧回答" * 100)
    _add(svc, "u2", "当前问题")
    set_compaction(monkeypatch, token_limit=10, keep_recent_tokens=keep_recent_tokens)
    _patch_summary(monkeypatch, "摘要")

    out, compacted = asyncio.run(
        S.maybe_run_pre_turn_compaction(
            CHAT_ID, S.load_history(svc, CHAT_ID), model_name="any", context_window=128_000
        )
    )
    stored = svc.get_latest_compaction_checkpoint(CHAT_ID).extra_data["replacement_history"]
    assert compacted is True
    assert C.is_summary_message(out[0]["content"])
    assert out[1:] == [{"role": "user", "content": "当前问题"}]
    assert stored == (out if keep_recent_tokens else out[:1])
    assert S.pop_compaction_notice(svc, CHAT_ID) is True
    assert S.pop_compaction_notice(svc, CHAT_ID) is False, "the user is told once"


@pytest.mark.parametrize(
    "error,calls_made,expected",
    [
        ("maximum context length is 1000 tokens", 3, "交接摘要"),
        ("Invalid API key provided", 1, None),
    ],
    ids=["window-exceeded-drops-oldest", "other-errors-do-not-retry"],
)
def test_summary_request_recovers_only_from_an_exceeded_window(
    monkeypatch, error, calls_made, expected
):
    endpoint = Endpoint("http://fake", "k", "test-model", api_protocol="chat_completions")
    monkeypatch.setattr(summary, "_resolve_summarizer_model", lambda: endpoint)
    monkeypatch.setattr(summary, "load_base_system_prompt", lambda: "SYS PROMPT")
    calls = []

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            calls.append(list(json["messages"]))
            if len(calls) <= 2:
                return SimpleNamespace(status_code=400, text=error, json=dict)
            reply = {"choices": [{"message": {"content": "交接摘要"}}]}
            return SimpleNamespace(status_code=200, text="", json=lambda: reply)

    monkeypatch.setattr(summary.httpx, "AsyncClient", Client)
    result = {"type": "tool_result", "id": "t1", "name": "db_query", "output": "1234.5 亿元"}
    history = [{"role": "user", "content": f"历史消息{i}，" * 30} for i in range(30)]
    history.append({"role": "tool", "content": [result]})

    assert asyncio.run(summary.summarize(history, timeout=5)) == expected
    assert len(calls) == calls_made
    # The system head and the closing instruction survive; the oldest history goes first.
    assert calls[-1][0]["role"] == "system"
    assert calls[-1][-1]["content"] == C.SUMMARIZATION_PROMPT
    assert ("历史消息0" in str(calls[-1])) is (expected is None)
    # Chat endpoints do not accept a bare tool row: it is sent as labelled user text.
    assert calls[-1][-2]["role"] == "user"
    assert "[tool_result db_query]" in calls[-1][-2]["content"]
    assert "1234.5" in calls[-1][-2]["content"]
