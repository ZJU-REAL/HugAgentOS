"""The completion boundary queries only when a notice may have turned pending, and never loses one."""
from sqlalchemy import update

from core.foundation.db.models.command import CommandTask
from core.foundation.harness.hooks import HookStage, Invocation
from core.workspace.sandbox.commands import store
from core.workspace.sandbox.commands.completion_hook import command_completion_hooks
from tests.orchestration.command_test_support import source_run
from tests.orchestration.test_background_commands import command_db, request  # noqa: F401


def _boundary(run_id, stage=HookStage.TRANSFORM_CONTEXT):
    return Invocation.create(run_id=run_id, stage=stage, operation_name="agent_reasoning",
                             data={"identity": {"chat_id": "c", "user_id": "u"}, "context_items": []})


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
