"""Measured post-turn usage must not be vetoed by the byte estimator."""

import asyncio
from types import SimpleNamespace

import pytest
from core.chat import inflight
from core.chat.compaction.coordinator import CompactionCoordinator
from core.chat.compaction.service import _load_history
from core.chat.constants import IN_FLIGHT_KEY
from core.chat.service import ChatService
from core.db.models import ChatSession
from core.llm.context import budget
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.llm.context_test_support import set_compaction

CHAT = "covered-growth"
INPUTS = {
    "system_prompt": "",
    "context_window": 36000,
    "model_name": "qwen",
    "model_provider_id": "test-provider",
}
USAGE = {
    "schema_version": "context-usage.v2",
    "source": "provider",
    "exact": True,
    "used_tokens": 40000,
    "captured_at_ms": 1000,
    **INPUTS,
}


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"source": "backend_estimate"},
        {"exact": False},
        {"model_provider_id": "other"},
        {"context_window": 128000},
        {"captured_at_ms": 0},
        {"used_tokens": True},
    ],
)
def test_only_a_matching_provider_measurement_replaces_the_estimate(change):
    usage = {"context_usage": {**USAGE, **change}}
    row = SimpleNamespace(role="assistant", chat_seq=2, extra_data=usage)
    snapshot = SimpleNamespace(source_rows=(row,), covered_seq=2)
    expected = 200 if change else 40000
    assert budget.resolve_snapshot_active_tokens(snapshot, INPUTS, 200) == expected
    # A later user row, or a checkpoint covering the row, makes the measurement stale.
    later = SimpleNamespace(role="user", chat_seq=3, extra_data={})
    for stale in (
        SimpleNamespace(source_rows=(row, later), covered_seq=3),
        SimpleNamespace(source_rows=(), covered_seq=2),
    ):
        assert budget.resolve_snapshot_active_tokens(stale, INPUTS, 200) == 200


@pytest.mark.parametrize(
    "phase, pending", [("mid_turn", True), ("post_turn", True), ("mid_turn", False)]
)
def test_finalizing_covered_assistant_fences_only_mid_turn_checkpoint(
    db_session, monkeypatch, phase, pending
):
    db_session.add(ChatSession(chat_id=CHAT, user_id="u1", title="test"))
    db_session.commit()
    svc = ChatService(db_session)
    question = {"message_id": "question", "chat_id": CHAT, "role": "user", "content": "original"}
    svc.message_repo.create(question)
    answer = svc.message_repo.create(
        {
            "message_id": "answer",
            "chat_id": CHAT,
            "role": "assistant",
            "content": "before",
            "extra_data": {IN_FLIGHT_KEY: inflight.mark("growth-run", "running")},
        }
    )
    checkpoint = svc.add_compaction_checkpoint(
        CHAT,
        summary_text="old summary",
        replacement_history=[{"role": "user", "content": "old summary"}],
        covered_seq=answer.chat_seq,
        replacement_manifest={"phase": phase},
    )
    # The whole assistant row is covered by the checkpoint.
    assert svc.acquire_compaction_snapshot(CHAT, owner="stale", lease_seconds=60) is None
    captured_at_ms = int(checkpoint.created_at.timestamp() * 1000) + 1
    svc.upsert_message(
        CHAT,
        "assistant",
        "after additional model step",
        message_id="answer",
        extra_data={"context_usage": {**USAGE, "captured_at_ms": captured_at_ms}},
        commit=False,
        invalidate_mid_turn_checkpoint=pending,
    )
    db_session.commit()
    current = svc.get_latest_compaction_checkpoint(CHAT)
    if phase == "post_turn" or not pending:
        assert current.message_id == checkpoint.message_id
        return
    assert current is None
    assert "after additional model step" in str(_load_history(svc, CHAT, repair=False))

    # The measured 40k crosses the limit although the few stored bytes would not.
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    set_compaction(monkeypatch, enabled=True, keep_recent_tokens=1)

    async def summarize(history, *, timeout):
        return "complete summary"

    monkeypatch.setattr("core.chat.compaction.summary._summarize", summarize)
    assert asyncio.run(CompactionCoordinator(CHAT).compact(budget_inputs=INPUTS, token_limit=29520))
    db_session.expire_all()
    manifest = svc.get_latest_compaction_checkpoint(CHAT).extra_data["replacement_manifest"]
    assert manifest["phase"] == "post_turn"
    assert (manifest["trigger_active_tokens"], manifest["trigger_source"]) == (40000, "provider")
