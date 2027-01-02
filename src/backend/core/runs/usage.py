"""What one run spent and which model did its work, as every page shows it.

The recorded model calls decide. The summary kept on the run, then the one on its answer, only
speaks for runs without recorded calls: those from before the ledger, or whose calls name no usage.

The expressions are for queries over ``ChatRun`` that went through ``with_answer``.
"""

from core.foundation.db.models import ChatMessage, ChatRun, HarnessUsageAttempt
from core.foundation.harness.constants import SIDE_CALL_SOURCES
from core.models.labels import ModelLabels
from sqlalchemy import case, func, select


def own_work():
    """SQL condition on ``HarnessUsageAttempt``: the task's own work, not an auxiliary call.

    Auxiliary calls (evaluation gate, follow-ups, intent recognition) are real spend, but they must
    not inflate calls or complexity, raise a retry anomaly or name the run's model.
    """
    source = HarnessUsageAttempt.attempt_metadata["source"].as_string()
    return func.coalesce(source, "").not_in(SIDE_CALL_SOURCES)


def with_answer(query):
    """``query`` over ``ChatRun`` with each run's answer, if it has one."""
    return query.outerjoin(ChatMessage, ChatMessage.message_id == ChatRun.message_id)


def _calls(column, group):
    return (
        select(column)
        .where(HarnessUsageAttempt.run_id == ChatRun.run_id, HarnessUsageAttempt.kind == "model")
        .group_by(group)
        .correlate(ChatRun, ChatMessage)
    )


def run_tokens(*names: str):
    """SQL expression: the sum of a run's ``prompt_tokens`` and/or ``completion_tokens``."""
    spent = func.sum(HarnessUsageAttempt.prompt_tokens + HarnessUsageAttempt.completion_tokens)
    # No row unless the calls recorded usage, so both numbers always come from the same source.
    recorded = _calls(
        func.sum(sum(getattr(HarnessUsageAttempt, name) for name in names)),
        HarnessUsageAttempt.run_id,
    ).having(spent > 0)
    saved = sum(
        func.coalesce(ChatRun.usage[name].as_integer(), ChatMessage.usage[name].as_integer(), 0)
        for name in names
    )
    return func.coalesce(recorded.scalar_subquery(), saved)


def run_model(labels: ModelLabels):
    """SQL expression: the shown name of the model that made most of the run's own calls."""
    model, answer = HarnessUsageAttempt.model, labels.message_label()
    # Several providers can serve one model name; the answer knows which of them it was.
    shown = case((model == labels.message_name(), answer), else_=labels.name_label(model))
    used = (
        _calls(shown, model)
        .where(model != "", own_work())
        .order_by(func.count().desc(), func.min(HarnessUsageAttempt.attempt_seq))
        .limit(1)
    )
    return func.coalesce(used.scalar_subquery(), answer)
