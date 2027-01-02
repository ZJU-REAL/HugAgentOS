"""Measured post-turn usage must not be vetoed by the byte estimator."""

import asyncio
from types import SimpleNamespace

import pytest
from core.agent.context.budget import estimation
from core.chat.admission.sequencer import ChatSequencer
from core.chat.compaction.coordinator import CompactionCoordinator
from core.chat.compaction.service import load_history
from core.chat.service import ChatService
from core.foundation.db.models import ChatRun, ChatSession
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.llm.context_test_support import set_compaction
from tests.run_support import add_checkpoint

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
    assert estimation.resolve_snapshot_active_tokens(snapshot, INPUTS, 200) == expected
    # A later user row, or a checkpoint covering the row, makes the measurement stale.
    later = SimpleNamespace(role="user", chat_seq=3, extra_data={})
    for stale in (
        SimpleNamespace(source_rows=(row, later), covered_seq=3),
        SimpleNamespace(source_rows=(), covered_seq=2),
    ):
        assert estimation.resolve_snapshot_active_tokens(stale, INPUTS, 200) == 200


def test_answer_finished_after_a_mid_turn_summary_is_measured_and_summarised_next(
    db_session, monkeypatch
):
    """The covered part ends before the running answer, so its measurement drives the next summary."""
    db_session.add(ChatSession(chat_id=CHAT, user_id="u1", title="test"))
    db_session.commit()
    svc = ChatService(db_session)
    run = (
        ChatSequencer(db_session)
        .accept_main_run(chat_id=CHAT, user_id="u1", user_content="original", request_payload={})
        .run
    )
    checkpoint = add_checkpoint(
        svc,
        CHAT,
        summary_text="old summary",
        replacement_history=[{"role": "user", "content": "old summary"}],
        covered_seq=run.user_chat_seq,
        replacement_manifest={"phase": "mid_turn"},
    )
    # Nothing but the running answer is left to summarise.
    assert svc.acquire_compaction_snapshot(CHAT, owner="early", lease_seconds=60) is None
    svc.upsert_message(
        CHAT,
        "assistant",
        "after additional model step",
        message_id=run.message_id,
        extra_data={
            "context_usage": {
                **USAGE,
                "captured_at_ms": int(checkpoint.created_at.timestamp() * 1000) + 1,
            }
        },
    )
    db_session.query(ChatRun).update({"status": "completed", "writer_slot": None})
    db_session.commit()
    assert svc.get_latest_compaction_checkpoint(CHAT).message_id == checkpoint.message_id
    history = str(load_history(svc, CHAT, repair=False))
    assert "old summary" in history and "after additional model step" in history

    # The measured 40k crosses the limit although the few stored bytes would not.
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    set_compaction(monkeypatch, enabled=True, keep_recent_tokens=1)

    async def summarize(history, *, timeout):
        return "complete summary"

    monkeypatch.setattr("core.chat.compaction.summary.summarize", summarize)
    assert asyncio.run(CompactionCoordinator(CHAT).compact(budget_inputs=INPUTS, token_limit=29520))
    db_session.expire_all()
    manifest = svc.get_latest_compaction_checkpoint(CHAT).extra_data["replacement_manifest"]
    assert manifest["phase"] == "post_turn"
    assert (manifest["trigger_active_tokens"], manifest["trigger_source"]) == (40000, "provider")
