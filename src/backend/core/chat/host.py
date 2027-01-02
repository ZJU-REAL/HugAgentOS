"""What a chat run needs from this package and the ones below it, installed at startup."""

from core.agent.ports import register_parent_snapshot
from core.agent.tools.job_tool import register_job_operations
from core.agent.tools.reading.chat_history_tool import register_chat_history
from core.chat.compaction import service as compaction
from core.chat.projection.storage import chat_projection_codec
from core.chat.sessions.reference_tools import history_operations
from core.chat.steering.hook import SteeringHook
from core.foundation.harness.registry.core_services import (
    register_compaction_services,
    register_steering_policy,
)
from core.foundation.harness.registry.extension_points import register_hook_factory
from core.jobs.execution.agent import snapshot_parent_runtime
from core.jobs.reminder_hook import job_ledger_hooks
from core.jobs.tool_operations import job_operations
from core.runs.events.store import configure_projection
from core.runs.journal.context_stop import ContextStopCheckpoint


def register() -> None:
    configure_projection(chat_projection_codec())
    register_chat_history(history_operations)
    register_compaction_services(
        run=compaction.run_compaction,
        mid_turn=compaction.run_mid_turn_compaction,
        token_limit=compaction.resolve_token_limit,
        trigger_ratio=compaction.resolve_trigger_ratio,
        checkpoint=ContextStopCheckpoint,
    )
    register_job_operations(job_operations)
    register_steering_policy(SteeringHook)
    register_hook_factory(job_ledger_hooks)
    register_parent_snapshot(snapshot_parent_runtime)
