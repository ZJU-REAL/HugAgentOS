"""A run's log scope (run_id) and the HTTP requests (trace_ids) that acted on it."""

from __future__ import annotations

import asyncio

import core.foundation.observability.request_links as request_links
import core.runs.tasks as tasks
import pytest
from core.agent.interaction import store as interaction_store
from core.foundation.infra.logging import add_user_context, run_id_var, trace_id_var
from core.foundation.observability.ledger import DurableEventStore
from core.runs import control
from core.runs.journal.run_journal import RunJournal
from tests.db_support import file_engine, session_factory

RUN = "run-links"


@pytest.fixture()
def sessions(tmp_path, monkeypatch):
    engine = file_engine(tmp_path / "request-links.sqlite")
    factory = session_factory(engine)
    RunJournal(factory).accept(
        run_id=RUN,
        message_id="msg-links",
        chat_id="chat-links",
        user_id="user-links",
        request_payload={"kind": "chat"},
        recovery_snapshot={"kind": "chat", "worker_args": {}},
    )
    monkeypatch.setattr(request_links, "DurableEventStore", lambda: DurableEventStore(factory))
    yield factory
    engine.dispose()


def _links(factory):
    with factory() as db:
        return [
            (link["action"], link["trace_id"]) for link in request_links.list_request_links(db, RUN)
        ]


async def _settle_links():
    pending = [t for t in asyncio.all_tasks() if t.get_name().startswith("run_request_link:")]
    await asyncio.gather(*pending)


@pytest.mark.asyncio
async def test_run_task_logs_under_its_run_id_and_links_the_starting_request(sessions):
    seen = {}

    async def worker():
        seen["run_id"] = run_id_var.get()
        seen["request"] = request_links.current_request_trace()

    token = trace_id_var.set("trace-start")
    try:
        tasks.register_run_task(RUN, worker(), name=f"test:{RUN}")
        await control.tasks.process_state().active_runs[RUN]
    finally:
        trace_id_var.reset(token)
    await _settle_links()

    assert seen == {"run_id": RUN, "request": ""}  # inside the run, nothing counts as a request
    assert run_id_var.get() == ""  # the caller's context is untouched
    assert _links(sessions) == [("start", "trace-start")]


@pytest.mark.asyncio
async def test_answer_links_the_answering_request_to_the_run_that_asked(sessions):
    async def ask():
        await interaction_store.register("question", "chat-links", "q1", {"questions": []}, 60)

    run_token = run_id_var.set(RUN)
    try:
        await asyncio.create_task(ask())  # registered from inside the run's worker task
    finally:
        run_id_var.reset(run_token)

    trace_token = trace_id_var.set("trace-answer")
    try:
        assert await interaction_store.decide(
            "question", "chat-links", "q1", {"outcome": "answered"}
        )
    finally:
        trace_id_var.reset(trace_token)
        await interaction_store.remove("question", "chat-links", "q1")

    assert _links(sessions) == [("answer:question", "trace-answer")]


def test_log_lines_carry_the_run_id_without_overriding_an_explicit_one():
    token = run_id_var.set(RUN)
    try:
        assert add_user_context(None, "info", {"event": "x"})["run_id"] == RUN
        assert (
            add_user_context(None, "info", {"event": "x", "run_id": "other"})["run_id"] == "other"
        )
    finally:
        run_id_var.reset(token)
