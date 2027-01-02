"""Durable, idempotent tool side-effect execution and recovery."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace

import pytest
from agentscope.agent import Agent, ReActConfig
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock, ToolResultState, UserMsg
from agentscope.model import ChatResponse, ChatUsage
from agentscope.permission import PermissionContext, PermissionMode
from agentscope.tool import FunctionTool, Toolkit
from agentscope.tool._response import ToolChunk, ToolResponse
from core.agent.loop.state import AgentRuntimeState
from core.foundation.db.engine import Base  # noqa: F401
from core.foundation.db.models import (
    ChatRun,
    ChatSession,
    ToolCallLog,
    ToolEffectLease,
    ToolEffectLedger,
    ToolEffectReceipt,
)
from core.foundation.observability import log_records
from core.runs.journal.run_journal import RunJournal
from core.runs.tool_effects.adapters import _plain_replay_args, reconcile_scheduled_task_intent
from core.runs.tool_effects.errors import (
    ToolEffectError,
    ToolIdempotencyConflict,
    ToolIntentCommitError,
    ToolOutcomeUnknown,
)
from core.runs.tool_effects.gateway import ToolEffectGateway
from core.runs.tool_effects.journal import ToolEffectJournal
from core.runs.tool_effects.recovery import recover_incomplete_tool_effects
from core.runs.tool_effects.registry import DEFAULT_TOOL_RECOVERY_REGISTRY, ToolRecoveryRegistry
from core.runs.tool_effects.types import ToolCall, ToolIntent
from features.automation.models import ScheduledTask
from sqlalchemy import create_engine  # noqa: F401
from sqlalchemy.orm import sessionmaker  # noqa: F401
from sqlalchemy.pool import QueuePool
from tests.db_support import file_engine, session_factory
from tests.orchestration.conftest import UtcClock
from tests.orchestration.hook_support import durable_adapter, make_adapter


class MutableClock(UtcClock):
    def __init__(self) -> None:
        super().__init__(datetime.now(timezone.utc))


def begin_test_intent(
    ledger: ToolEffectJournal,
    run_id: str,
    *,
    owner: str = "worker",
    claim_owner: str = "invocation",
    tool_call_id: str | None = None,
    tool_name: str = "Read",
    args: dict | None = None,
    recovery_policy: str = "replay_safe",
    idempotency_key: str | None = None,
    **extra,
):
    return ledger.begin_intent(
        ToolCall(
            run_id=run_id,
            owner=owner,
            tool_call_id=tool_call_id or f"call-{run_id}",
            tool_name=tool_name,
            args={"path": "/tmp/a"} if args is None else args,
            idempotency_key=idempotency_key,
        ),
        claim_owner=claim_owner,
        recovery_policy=recovery_policy,
        **extra,
    )


async def execute_tool(gateway: ToolEffectGateway, *, invoke, **call):
    """The result of one tool call that goes through *gateway*."""
    return (await gateway.execute_outcome(ToolCall(**call), invoke)).result


def expire_leases(
    sessions, run_ids, *, effect_id: str | None = None, now: datetime | None = None
) -> None:
    if isinstance(run_ids, str):
        run_ids = [run_ids]
    expired = (now or datetime.now(timezone.utc)) - timedelta(seconds=1)
    with sessions() as db:
        db.query(ChatRun).filter(ChatRun.run_id.in_(run_ids)).update(
            {"lease_expires_at": expired}, synchronize_session=False
        )
        if effect_id is not None:
            db.query(ToolEffectLease).filter(ToolEffectLease.effect_id == effect_id).update(
                {"lease_expires_at": expired}
            )
        db.commit()


def ledger_event_types(
    sessions, *, run_id: str | None = None, effect_id: str | None = None, by_created: bool = False
) -> list[str]:
    with sessions() as db:
        q = db.query(ToolEffectLedger)
        if run_id is not None:
            q = q.filter(ToolEffectLedger.run_id == run_id)
        if effect_id is not None:
            q = q.filter(ToolEffectLedger.effect_id == effect_id)
        order_col = ToolEffectLedger.created_at if by_created else ToolEffectLedger.event_id
        return [row.event_type for row in q.order_by(order_col).all()]


async def act_on_tool(
    middleware, agent, call_id: str, tool_name: str, handler, *, input_json: str = "{}"
):
    return [
        item
        async for item in middleware.on_acting(
            agent,
            {"tool_call": ToolCallBlock(id=call_id, name=tool_name, input=input_json)},
            handler,
        )
    ]


def make_tool_model(
    responses, *, model_name: str = "test-tool-model", expected_tool: str | None = None
):
    class _Model:
        formatter = OpenAIChatFormatter()
        model = model_name
        context_size = 32768

        def __init__(self):
            self.calls = 0

        async def __call__(self, messages, tools=None, **_kwargs):
            del messages
            self.calls += 1
            if self.calls == 1 and expected_tool is not None:
                assert any(item["function"]["name"] == expected_tool for item in tools)
            idx = min(self.calls - 1, len(responses) - 1)
            content, is_last = responses[idx]
            return ChatResponse(
                content=content,
                is_last=is_last,
                usage=ChatUsage(input_tokens=1, output_tokens=1, time=0.01),
            )

        async def count_tokens(self, messages, tools=None):
            del messages, tools
            return 1

    return _Model()


@pytest.fixture()
def effect_env(tmp_path):
    engine = file_engine(tmp_path / "tool-effects.sqlite")
    sessions = session_factory(engine)

    def make_run(
        run_id: str,
        *,
        owner: str = "worker",
        user_id: str = "user-1",
        chat_id: str = "chat-1",
    ) -> None:
        with sessions() as db:
            if db.get(ChatSession, chat_id) is None:
                db.add(ChatSession(chat_id=chat_id, user_id=user_id, title="test"))
                db.commit()
        journal = RunJournal(sessions)
        journal.accept(
            run_id=run_id,
            message_id=f"msg-{run_id}",
            chat_id=chat_id,
            user_id=user_id,
            request_payload={"kind": "chat"},
            recovery_snapshot={"kind": "chat", "worker_args": {}},
        )
        assert journal.claim(run_id, owner=owner, lease_seconds=300)

    yield sessions, make_run
    engine.dispose()
