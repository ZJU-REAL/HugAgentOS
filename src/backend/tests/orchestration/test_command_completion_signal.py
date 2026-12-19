"""The completion boundary asks the database only when a notice can have turned pending.

Cost property: with the chat's notice signal unchanged, a reasoning boundary runs no query;
a commit that leaves a notice pending (in any process) moves the signal, and the next
boundary looks and delivers exactly as before.
"""
from sqlalchemy import update

from core.db.models.command import CommandTask
from core.harness.hooks import HookStage, Invocation
from core.sandbox.commands import store
from core.sandbox.commands.completion_hook import command_completion_hooks
from tests.orchestration.command_test_support import source_run
from tests.orchestration.test_background_commands import command_db, request  # noqa: F401


def _boundary(run_id, stage=HookStage.TRANSFORM_CONTEXT):
    return Invocation.create(run_id=run_id, stage=stage, operation_name="agent_reasoning",
                             data={"identity": {"chat_id": "c", "user_id": "u"}, "context_items": []})


def _counting_has_pending(monkeypatch):
    looks = []
    real = store.has_pending
    monkeypatch.setattr(store, "has_pending", lambda *a: looks.append(a) or real(*a))
    return looks


def _finished_background_command():
    row = store.create(request(), "c", None)
    store.attach(row["task_id"], "owner", {"status": "running", "session_id": "p"}, None)
    store.collect(row["task_id"], "owner", {"status": "exited", "exit_code": 0, "stdout": "ok"})
    return row["task_id"]


async def test_boundaries_query_only_after_a_notice_turned_pending(command_db, monkeypatch):
    run_id = source_run(command_db)
    looks = _counting_has_pending(monkeypatch)
    context, _finish = command_completion_hooks()

    assert not (await context.handler(_boundary(run_id))).patch  # first boundary looks
    assert not (await context.handler(_boundary(run_id))).patch
    assert len(looks) == 1

    task_id = _finished_background_command()
    delivered = await context.handler(_boundary(run_id))
    assert task_id in delivered.patch["context_items"][0]["content"]
    assert store.snapshot(task_id)["notice_status"] == "delivered"
    # A delivering boundary takes a bounded batch: the next one looks for what it left.
    assert not (await context.handler(_boundary(run_id))).patch
    assert not (await context.handler(_boundary(run_id))).patch
    assert len(looks) == 3


async def test_notices_beyond_one_batch_reach_the_next_boundary(monkeypatch):
    from core.sandbox.commands import completion_hook

    pending = [{"task_id": "t1"}, {"task_id": "t2"}]
    looks = []
    monkeypatch.setattr(store, "has_pending", lambda *a: looks.append(a) or bool(pending))
    monkeypatch.setattr(completion_hook.delivery, "reserve_boundary", lambda *a: [pending.pop(0)])
    monkeypatch.setattr(completion_hook.delivery, "notice_text", lambda rows: rows[0]["task_id"])
    context, _finish = command_completion_hooks()

    assert (await context.handler(_boundary("r"))).patch["context_items"][0]["content"] == "t1"
    assert (await context.handler(_boundary("r"))).patch["context_items"][0]["content"] == "t2"
    assert not (await context.handler(_boundary("r"))).patch
    assert not (await context.handler(_boundary("r"))).patch
    assert len(looks) == 3


async def test_a_notice_whose_signal_was_lost_is_found_by_the_finish_check(command_db, monkeypatch):
    run_id = source_run(command_db)
    context, finish = command_completion_hooks()
    await context.handler(_boundary(run_id))
    row = store.create(request(), "c", None)
    with command_db() as db:  # pending without the signal, as if its publish was lost
        db.execute(update(CommandTask).where(CommandTask.task_id == row["task_id"])
                   .values(status="completed", background=True, notice_status="pending"))
        db.commit()
    assert not (await context.handler(_boundary(run_id))).patch

    assert (await finish.handler(_boundary(run_id, HookStage.BEFORE_FINISH))).patch == {"continue_run": True}
    delivered = await context.handler(_boundary(run_id))
    assert row["task_id"] in delivered.patch["context_items"][0]["content"]


async def test_a_new_run_looks_at_its_first_boundary(command_db, monkeypatch):
    first_run = source_run(command_db)
    looks = _counting_has_pending(monkeypatch)
    context, _finish = command_completion_hooks()
    await context.handler(_boundary(first_run))
    await context.handler(_boundary("another-run"))
    assert len(looks) == 2
