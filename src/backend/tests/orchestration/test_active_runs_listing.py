"""The sidebar's active-run listing reads live and recently started runs separately."""

from __future__ import annotations

from datetime import timedelta

import core.runs.runtime as runtime
from core.db.models import ChatRun, ChatSession
from core.infra.time import utc_now
from core.runs.journal import RunJournal
from tests.orchestration.recovery_test_support import recovery_env  # noqa: F401


def _accept(journal, run_id, chat_id, user_id="user-1", kind="chat"):
    journal.accept(
        run_id=run_id,
        message_id="msg-" + run_id,
        chat_id=chat_id,
        user_id=user_id,
        request_payload={"kind": kind},
        recovery_snapshot={"kind": kind, "worker_args": {}},
    )


def test_live_and_recent_runs_merge_without_duplicates(recovery_env):  # noqa: F811
    sessions = recovery_env
    with sessions() as db:
        for chat_id in ("chat-old-live", "chat-old-done", "chat-new-done", "chat-new-live"):
            db.add(ChatSession(chat_id=chat_id, user_id="user-1", title=chat_id))
        db.commit()
    journal = RunJournal(sessions)
    for run_id, chat_id in (
        ("run-old-live", "chat-old-live"),
        ("run-old-done", "chat-old-done"),
        ("run-new-done", "chat-new-done"),
        ("run-new-live", "chat-new-live"),
    ):
        _accept(journal, run_id, chat_id)
    now = utc_now()
    with sessions() as db:
        # Started two hours ago and still running: listed as live, outside the window.
        db.get(ChatRun, "run-old-live").created_at = now - timedelta(hours=2)
        # Finished two hours ago: in neither half.
        old_done = db.get(ChatRun, "run-old-done")
        old_done.created_at = now - timedelta(hours=2)
        old_done.status = "completed"
        # Finished a minute ago: only in the recent window.
        new_done = db.get(ChatRun, "run-new-done")
        new_done.created_at = now - timedelta(seconds=60)
        new_done.status = "completed"
        # Live and inside the window: matched by both halves, reported once.
        db.get(ChatRun, "run-new-live").created_at = now - timedelta(seconds=5)
        db.commit()

    live, recent = runtime.list_active_runs_for_user("user-1", recent_seconds=600)

    assert [row.run_id for row in live] == ["run-new-live", "run-old-live"]
    assert recent == ["chat-new-live", "chat-new-done"]
    assert runtime.list_active_runs_for_user("user-1")[1] == []
