"""Context usage shown to the user: live snapshots and the history API projection."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from agentscope.message import Msg, TextBlock
from api.routes.v1.chats.history import get_context_usage
from core.agent.context.budget.usage import (
    build_compaction_context_usage,
    build_context_usage_snapshot,
)
from core.agent.loop.streaming.streaming_agent import StreamingAgent
from core.agent.turn.preparation.budget import compaction_budget_inputs
from core.chat.service import ChatService
from core.foundation.db.models import ChatSession
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.llm.context_test_support import bare_compacting_agent, set_compaction
from tests.run_support import add_checkpoint

CHAT = "usage-audit"


def _agent():
    sizes = {"system_rule": 30, "assistant_history": 25, "tool_result": 15, "attachment": 10}
    included = [
        {"kind": kind, "visibility": "model", "final_tokens": size} for kind, size in sizes.items()
    ]
    included.append({"kind": "reference", "visibility": "manifest_only", "final_tokens": 999})
    return SimpleNamespace(
        request_context_manifest={
            "used_tokens": 80,
            "budget_details": {"context_window": 1_000, "tool_reserve_tokens": 20},
            "included": included,
        },
        model=SimpleNamespace(context_size=1_000, model="demo"),
        state=SimpleNamespace(model_name="demo", model_provider_id="p1"),
        observe_context_tokens=lambda prompt, completion: None,
    )


@pytest.mark.parametrize(
    "prompt,completion,source,used,breakdown",
    [
        (120, 30, "provider", 150, {"messages": 60, "tools": 18, "files": 12, "system": 60}),
        (0, 0, "backend_estimate", 100, {"messages": 25, "tools": 15, "files": 10, "system": 50}),
        (0, 30, "backend_estimate", 130, None),
    ],
    ids=["provider-usage", "no-usage", "partial-usage"],
)
def test_usage_total_is_exact_only_with_provider_usage(prompt, completion, source, used, breakdown):
    snapshot = build_context_usage_snapshot(
        _agent(), prompt_tokens=prompt, completion_tokens=completion, model_call_index=2
    )
    assert (snapshot["source"], snapshot["exact"]) == (source, source == "provider")
    assert snapshot["prompt_tokens"] == (prompt or 100)
    assert snapshot["completion_tokens"] == completion
    assert snapshot["used_tokens"] == sum(snapshot["breakdown"].values()) == used
    assert (snapshot["context_window"], snapshot["model_call_index"]) == (1_000, 2)
    if breakdown:
        assert snapshot["breakdown"] == {"thinking": 0, "input": 0, **breakdown}


def test_usage_belongs_to_the_endpoint_that_answered():
    """After a failover, neither the primary's manifest nor its selection describes the call."""
    agent = SimpleNamespace(
        model=SimpleNamespace(
            model="fallback", context_size=128_000, resolved_model_provider_id="fallback-provider"
        ),
        state=SimpleNamespace(model_provider_id="primary-provider"),
        request_context_manifest={"budget_details": {"context_window": 36_000}},
    )
    usage = build_context_usage_snapshot(
        agent, prompt_tokens=40_000, completion_tokens=2, model_call_index=1
    )
    assert usage["context_window"] == 128_000
    inputs = compaction_budget_inputs(agent, 128_000)
    assert usage["model_provider_id"] == inputs["model_provider_id"] == "fallback-provider"


def test_model_call_end_emits_live_usage_that_an_auxiliary_call_can_restore():
    ModelCallEndEvent = type("ModelCallEndEvent", (), {"input_tokens": 120, "output_tokens": 30})
    streaming = StreamingAgent(_agent(), mcp_clients=[])

    events = asyncio.run(streaming.map_event(ModelCallEndEvent()))
    [usage] = [payload for kind, payload in events if kind == "context_usage"]
    assert (usage["source"], usage["used_tokens"]) == ("provider", 150)
    assert streaming.get_usage()["context_tokens"] == 150

    primary = streaming.get_context_usage()
    streaming.restore_context_usage({**primary, "used_tokens": 999})
    assert streaming.get_context_usage()["used_tokens"] == 999
    streaming.restore_context_usage(primary)
    assert streaming.get_context_usage()["used_tokens"] == 150


# ── History API projection ───────────────────────────────────────────────────


@pytest.fixture
def compacted_chat(db_session):
    """An answer measured at 750 tokens, then covered by a checkpoint estimated at 82."""
    db_session.add(ChatSession(chat_id=CHAT, user_id="u1", title="audit"))
    db_session.commit()
    svc = ChatService(db_session)
    usage = build_context_usage_snapshot(
        _agent(), prompt_tokens=700, completion_tokens=50, model_call_index=1
    )
    row = svc.message_repo.create(
        {
            "message_id": "answer",
            "chat_id": CHAT,
            "role": "assistant",
            "content": "old answer",
            "extra_data": {"context_usage": usage},
        }
    )
    estimate = {
        "system_prompt_tokens": 40,
        "tool_schema_tokens": 20,
        "message_tokens": 15,
        "provider_overhead_tokens": 7,
    }
    replacement = build_compaction_context_usage(
        estimate, context_window=1000, model_name="demo", model_provider_id="p1"
    )
    checkpoint = add_checkpoint(
        svc,
        CHAT,
        summary_text="summary",
        replacement_history=[{"role": "user", "content": "summary"}],
        covered_seq=row.chat_seq,
        replacement_manifest={"replacement_context_usage": replacement},
    )
    return SimpleNamespace(svc=svc, row=row, checkpoint=checkpoint, usage=usage)


def _read(db):
    return get_context_usage(CHAT, user=SimpleNamespace(user_id="u1"), db=db)["data"]


def test_endpoint_projects_the_compressed_total_of_one_checkpoint_revision(
    db_session, compacted_chat, monkeypatch
):
    original = ChatService.get_latest_compaction_checkpoint
    reads = []

    def read_once(self, chat_id):
        reads.append(chat_id)
        assert len(reads) == 1, "one response must not combine successive checkpoints"
        return original(self, chat_id)

    monkeypatch.setattr(ChatService, "get_latest_compaction_checkpoint", read_once)
    data = _read(db_session)
    assert data["context_usage"]["used_tokens"] == 82
    assert data["context_usage"]["source"] == "compaction_estimate"
    assert data["context_usage"]["checkpoint_id"] == data["context_compaction"]["checkpoint_id"]


def test_same_assistant_row_measured_after_midturn_checkpoint_supersedes_it(
    db_session, compacted_chat
):
    compacted_chat.checkpoint.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    usage = {**compacted_chat.usage, "captured_at_ms": 1767225601000}
    compacted_chat.svc.update_message_extra_data("answer", {"context_usage": usage})
    db_session.commit()
    data = _read(db_session)
    assert data["context_usage"]["used_tokens"] == 750
    assert "context_usage" not in data["context_compaction"]


def test_midturn_checkpoint_counts_the_active_system_and_tool_surface(
    db_session, compacted_chat, monkeypatch
):
    new_input = {"message_id": "new", "chat_id": CHAT, "role": "user", "content": "new input"}
    compacted_chat.svc.message_repo.create(new_input)
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    set_compaction(monkeypatch, keep_recent_tokens=1)

    async def summarize(history, **kwargs):
        return "short summary"

    monkeypatch.setattr("core.chat.compaction.summary.summarize", summarize)
    agent = bare_compacting_agent(
        [
            Msg(name="user", role="user", content=[TextBlock(text="old " * 200)]),
            Msg(name="assistant", role="assistant", content=[TextBlock(text="tail")]),
        ],
        chat_id=CHAT,
        sys_prompt="S" * 400,
        tool_schemas=[{"name": "search", "description": "T" * 80}],
    )
    agent.state.model_provider_id = "p1"
    agent.observe_context_tokens(900, 10)
    asyncio.run(agent.compress_context())
    db_session.expire_all()
    compressed = _read(db_session)["context_usage"]
    assert compressed["source"] == "compaction_estimate"
    assert (compressed["context_window"], compressed["model_provider_id"]) == (1000, "p1")
    # The exact frozen system prompt alone is 100 estimated tokens.
    assert compressed["breakdown"]["system"] == 143
