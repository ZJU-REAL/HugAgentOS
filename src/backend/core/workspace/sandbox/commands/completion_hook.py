"""Expose terminal command facts at safe reasoning and finish boundaries."""

import asyncio

from core.foundation.harness.constants import KIND_REMINDER, POLICY_NEVER
from core.foundation.harness.hooks import Decision, HookSpec, HookStage
from core.foundation.infra import change_signal
from core.workspace.sandbox.commands import delivery, store
from core.workspace.sandbox.commands.context import notice_text


def _identity(invocation):
    identity = invocation.data.get("identity", {})
    chat_id, user_id = identity.get("chat_id"), identity.get("user_id")
    if not (invocation.run_id and chat_id and user_id):
        return None
    return chat_id, user_id


class CommandCompletion:
    """One assembled run's completion boundaries.

    A notice turns pending only in a commit that announces the chat's notice key
    (``change_signal.command_notice_key``), in any process. So the reasoning boundary asks the
    database only at its first call, after the signal moved, after a boundary that delivered a
    (bounded) batch, and after the finish boundary found an undelivered notice.
    """

    def __init__(self):
        self._run_id = None
        self._gate = None  # settled at the version of the last look that left nothing pending

    async def inject(self, invocation):
        if invocation.operation_name != "agent_reasoning":
            return Decision()
        ids = _identity(invocation)
        if ids is None:
            return Decision()
        chat_id, user_id = ids
        if invocation.run_id != self._run_id:
            self._run_id = invocation.run_id
            self._gate = change_signal.Gate(change_signal.command_notice_key(user_id, chat_id))
        version = self._gate.moved()
        if version is None:
            return Decision()
        if not await asyncio.to_thread(store.has_pending, chat_id, user_id):
            self._gate.settle(version)
            return Decision()
        rows = await asyncio.to_thread(
            delivery.reserve_boundary, chat_id, user_id, invocation.run_id
        )
        if not rows:
            self._gate.settle(version)
            return Decision()
        # A boundary delivers a bounded batch; whatever it left pending is found by the
        # next boundary's look, which also settles the gate once nothing is left.
        self._gate.rearm()
        item = dict(
            content=notice_text(rows),
            kind=KIND_REMINDER,
            origin="harness:command_completion",
            trust="system",
            priority=950,
            token_budget=4000,
            truncation_policy=POLICY_NEVER,
        )
        return Decision.modify({"context_items": [*invocation.data.get("context_items", ()), item]})

    async def finish(self, invocation):
        ids = _identity(invocation)
        if ids is None:
            return Decision()
        chat_id, user_id = ids
        if await asyncio.to_thread(store.has_pending, chat_id, user_id):
            if self._gate is not None:
                self._gate.rearm()  # the run continues to deliver it: its next boundary looks
            return Decision.modify({"continue_run": True})
        return Decision()


def command_completion_hooks():
    completion = CommandCompletion()
    return (
        HookSpec(
            "command_completion_context",
            HookStage.TRANSFORM_CONTEXT,
            completion.inject,
            priority=90,
            timeout_ms=30000,
            mutable_fields=frozenset({"context_items"}),
        ),
        HookSpec(
            "command_completion_finish",
            HookStage.BEFORE_FINISH,
            completion.finish,
            priority=90,
            timeout_ms=30000,
            mutable_fields=frozenset({"continue_run"}),
        ),
    )
