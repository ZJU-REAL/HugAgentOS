"""Shared fakes, clocks, fixtures, and workflow helpers for orchestration tests."""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import core.agent.turn.preparation.subagents as subagents_module
import core.agent.turn.preparation.targets as targets_module
import core.jobs.execution.callback as jobs_callback
import core.jobs.execution.owner as jobs_owner
import core.jobs.execution.supervisor as jobs_supervisor
import core.jobs.notifications as jobs_notifications
import fakeredis.aioredis
import pytest
from core.agent import assembly as factory_module
from core.agent.citations import allocator as allocator_module
from core.agent.loop.streaming import streaming_agent as streaming_module
from core.agent.turn.memory import identity as memory_identity_module
from core.agent.turn.memory import session as memory_session_module
from core.agent.turn.memory.session import SessionMemory
from core.agent.turn.preparation import budget
from core.agent.turn.wrap_up import evolution
from core.capabilities.catalog import resolver as catalog_resolver
from core.chat.worker.turn_state import TurnInput
from core.foundation.config.settings import AppSettings
from core.foundation.db.models import ChatRun, ChatSession
from core.foundation.infra.concurrency import background
from core.foundation.observability import log_writer
from core.jobs import attempts
from core.runs import tasks as run_tasks
from core.runs.journal.run_journal import RunJournal
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tests.db_support import file_engine, memory_engine, session_factory, share_factory
from tests.run_support import launch_unsequenced_run


class UtcClock:
    """Controllable UTC datetime clock for journal / lease / steer queue tests."""

    def __init__(self, start: datetime | None = None) -> None:
        self.value = start or datetime(2026, 8, 24, 0, 0, tzinfo=timezone.utc)

    @property
    def now(self) -> datetime:
        return self.value

    @now.setter
    def now(self, val: datetime) -> None:
        self.value = val

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += timedelta(seconds=seconds)


class _FakeStreamPipeline:
    def __init__(self, redis: "FakeStreamRedis") -> None:
        self._redis = redis
        self._queued: list = []
        self._immediate = False  # As in redis-py: after watch() commands run at once.

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def watch(self, *_keys):
        self._immediate = True
        return True

    def xrevrange(self, key, max="+", min="-", count=1):
        if self._immediate:
            return self._redis.xrevrange(key, max=max, min=min, count=count)
        self._queued.append(("xrevrange", key, max, min, count))
        return self

    def multi(self):
        self._immediate = False
        self._queued.clear()

    def hgetall(self, key):
        self._queued.append(("hgetall", key))
        return self

    def hset(self, key, mapping=None, **_kw):
        self._queued.append(("hset", key, dict(mapping or {})))
        return self

    def xrange(self, key, min="-", max="+", count=None):
        self._queued.append(("xrange", key, min, max, count))
        return self

    def xadd(self, key, fields, maxlen=None, approximate=None):
        self._queued.append(("xadd", key, dict(fields), maxlen, approximate))
        return self

    def expire(self, key, ttl):
        self._queued.append(("expire", key, ttl))
        return self

    async def execute(self):
        results = []
        for op in self._queued:
            kind = op[0]
            if kind == "hgetall":
                results.append(dict(self._redis.hashes.get(op[1], {})))
            elif kind == "hset":
                self._redis.hashes.setdefault(op[1], {}).update(op[2])
                results.append(len(op[2]))
            elif kind == "xrange":
                entries = list(self._redis.streams.get(op[1], []))
                results.append(entries[: op[4]] if op[4] is not None else entries)
            elif kind == "xrevrange":
                results.append(
                    await self._redis.xrevrange(op[1], max=op[2], min=op[3], count=op[4])
                )
            elif kind == "xadd":
                results.append(
                    await self._redis.xadd(op[1], op[2], maxlen=op[3], approximate=op[4])
                )
            elif kind == "expire":
                results.append(await self._redis.expire(op[1], op[2]))
        self._queued.clear()
        return results


class FakeStreamRedis:
    """In-memory Redis stream fake supporting xrevrange / xrange / xadd / expire / pipeline."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict]]] = {}
        self.hashes: dict[str, dict[str, Any]] = {}
        self._seq = 0

    def seed(self, key: str, last_write_ms: int) -> None:
        self.streams[key] = [(f"{last_write_ms}-0", {"data": "{}"})]

    def pipeline(self, transaction: bool = True) -> _FakeStreamPipeline:
        del transaction
        return _FakeStreamPipeline(self)

    async def xrevrange(self, key, max="+", min="-", count=1):
        entries = self.streams.get(key, [])
        return list(reversed(entries))[:count]

    async def xrange(self, key, min="-", max="+", count=None):
        entries = list(self.streams.get(key, []))
        return entries[:count] if count is not None else entries

    async def xadd(self, key, fields, maxlen=None, approximate=None):
        self._seq += 1
        entry_id = f"9999999999999-{self._seq}"
        self.streams.setdefault(key, []).append((entry_id, dict(fields)))
        return entry_id

    async def expire(self, key, ttl):
        return True

    async def delete(self, *keys):
        for key in keys:
            self.streams.pop(key, None)
            self.hashes.pop(key, None)
        return len(keys)


async def async_noop(*_args, **_kwargs):
    return None


class _DummySession:
    def __enter__(self):
        return SimpleNamespace()

    def __exit__(self, *_args):
        return False


def make_fake_streaming_agent(stream_fn):
    """Build a FakeStreamingAgent class delegating ``stream`` to ``stream_fn``."""

    class FakeStreamingAgent:
        def __init__(self, agent, _clients):
            self.agent = agent

        async def stream(self, messages, context):
            async for item in stream_fn(self, messages, context):
                yield item

        async def aget_usage(self):
            return {}

        def get_context_usage(self, _usage):
            return None

        async def shutdown(self):
            return None

    return FakeStreamingAgent


async def no_session_memory(*_args, **_kwargs) -> SessionMemory:
    return SessionMemory(chat_id="", scope_user_id="", workspace_id="default", memory_enabled=False)


def patch_streaming_workflow(
    monkeypatch,
    *,
    stream_fn=None,
    create_agent=None,
    patch_db_session: bool = True,
) -> None:
    """Stub the common dependencies of ``runner.astream_chat_workflow``."""
    from core.capabilities.agents import builtin as builtin_subagents
    from core.capabilities.agents import edition as user_agent_service
    from core.chat.compaction import service as compaction_service
    from core.foundation.auth.accounts import users as user_service
    from core.foundation.db import engine as db_engine

    if create_agent is None:

        async def create_agent(request, inputs=None):
            return (
                SimpleNamespace(
                    model=SimpleNamespace(model="test-model", context_size=32_768),
                    state=SimpleNamespace(ontology_runtime={}),
                ),
                [],
            )

    async def _no_identity(_user_id):
        return ""

    async def _no_compaction(_chat_id, messages, **_kwargs):
        return messages, None

    if patch_db_session:
        monkeypatch.setattr(db_engine, "SessionLocal", lambda: _DummySession())
    monkeypatch.setattr(
        user_agent_service,
        "UserAgentService",
        lambda _db: SimpleNamespace(list_for_user=lambda _user_id: []),
    )
    monkeypatch.setattr(
        user_service,
        "UserService",
        lambda _db: SimpleNamespace(get_disabled_builtin_subagent_ids=lambda _user_id: set()),
    )
    monkeypatch.setattr(builtin_subagents, "merge_builtin_subagents", lambda *_a, **_kw: [])
    monkeypatch.setattr(compaction_service, "maybe_run_pre_turn_compaction", _no_compaction)
    monkeypatch.setattr(factory_module, "create_agent_executor", create_agent)
    monkeypatch.setattr(memory_session_module, "open_session_memory", no_session_memory)
    monkeypatch.setattr(memory_identity_module, "build_user_identity_block", _no_identity)
    monkeypatch.setattr(allocator_module, "anchor_start_for_chat", lambda _chat_id: 0)
    monkeypatch.setattr(catalog_resolver, "enabled_ids_from_context", lambda _ctx, _key: [])
    monkeypatch.setattr(targets_module, "resolve_mode_spec", lambda _ctx: None)
    if stream_fn is not None:
        # Only the turn's own agent: tests may drive a real StreamingAgent from ``stream_fn``.
        fake = SimpleNamespace(StreamingAgent=make_fake_streaming_agent(stream_fn))
        monkeypatch.setattr("core.agent.turn.preparation.turn_agent.streaming_agent", fake)


def stub_turn_runtime(monkeypatch, *, create_agent, adapter) -> None:
    """Run the real preparation phases with agent, memory, catalog and budget lookups stubbed."""

    async def empty(*_args, **_kwargs):
        return ""

    async def no_episode(**_kwargs):
        return None

    monkeypatch.setattr(factory_module, "create_agent_executor", create_agent)
    monkeypatch.setattr(streaming_module, "StreamingAgent", adapter)
    monkeypatch.setattr(memory_session_module, "open_session_memory", no_session_memory)
    monkeypatch.setattr(memory_session_module, "resolve_session_memory", empty)
    monkeypatch.setattr(memory_identity_module, "build_user_identity_block", empty)
    monkeypatch.setattr(allocator_module, "anchor_start_for_chat", lambda *_: 0)
    monkeypatch.setattr(targets_module, "resolve_mode_spec", lambda *_: None)
    monkeypatch.setattr(subagents_module, "accessible", lambda *_: [])
    direct = SimpleNamespace(name="Direct", extra_config={})
    monkeypatch.setattr(targets_module, "load_direct_user_agent", lambda *_: direct)
    monkeypatch.setattr(catalog_resolver, "enabled_ids_from_context", lambda _ctx, _key: [])
    monkeypatch.setattr(budget, "resolve_agent_model_runtime", lambda *_: ("test", 32000))
    monkeypatch.setattr(budget, "compaction_budget_inputs", lambda *_: {})
    monkeypatch.setattr(log_writer, "start_subagent_log", empty)
    monkeypatch.setattr(log_writer, "finish_subagent_log", empty)
    monkeypatch.setattr(evolution, "assemble_episode_after_turn", no_episode)


async def drain_background():
    for _ in range(50):
        pending = [t for t in background.process_state().tasks if not t.done()]
        if not pending:
            return
        await asyncio.wait(pending, timeout=2)


async def start_test_run(
    admission_module,
    *,
    message: str = "hello",
    chat_id: str = "chat-1",
    user_id: str = "user-1",
    session_messages: list[dict[str, Any]] | None = None,
    effective_user_message: str | None = None,
    raw_user_message: str | None = None,
    context: dict[str, Any] | None = None,
    request_payload: Any = None,
    model_name: str = "test-model",
    **extra,
):
    """Invoke ``admission.start_run`` with standard single-chat test defaults."""
    kwargs: dict[str, Any] = dict(
        chat_id=chat_id,
        user_id=user_id,
        session_messages=(
            [{"role": "user", "content": message}] if session_messages is None else session_messages
        ),
        effective_user_message=(
            message if effective_user_message is None else effective_user_message
        ),
        raw_user_message=message if raw_user_message is None else raw_user_message,
        context={"user_id": user_id} if context is None else context,
        model_name=model_name,
        **extra,
    )
    if (accepted := kwargs.pop("accepted_run", None)) is not None:
        del kwargs["chat_id"], kwargs["user_id"]
        return await admission_module.start_run(accepted, TurnInput(**kwargs))
    return await launch_unsequenced_run(
        **kwargs,
        request_payload={"message": message} if request_payload is None else request_payload,
    )


@pytest.fixture()
def chat_run_env(tmp_path, monkeypatch):
    """Isolated SQLite DB + FakeRedis + seeded ``chat-1`` session for chat run tests."""
    engine = file_engine(tmp_path / "chat-run.sqlite")
    sessions = session_factory(engine)
    share_factory(monkeypatch, sessions)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("core.runs.events.store.get_redis", lambda **_: redis)
    monkeypatch.setattr("core.runs.events.store.redis_configured", lambda: True)
    run_tasks.process_state().active_runs.clear()
    with sessions() as db:
        db.add(ChatSession(chat_id="chat-1", user_id="user-1", title="test"))
        db.commit()
    sessions.redis = redis
    yield sessions
    run_tasks.process_state().active_runs.clear()
    engine.dispose()


def accept_chat_run(
    sessions,
    run_id: str,
    *,
    message_id: str | None = None,
    chat_id: str = "chat-1",
    user_id: str = "user-1",
    kind: str = "chat",
    request_payload: dict | None = None,
    recovery_snapshot: dict | None = ...,
    worker_args: dict | None = None,
):
    if recovery_snapshot is ...:
        recovery_snapshot = {
            "kind": kind,
            "worker_args": {} if worker_args is None else worker_args,
        }
    return RunJournal(sessions).accept(
        run_id=run_id,
        message_id=message_id or f"msg-{run_id}",
        chat_id=chat_id,
        user_id=user_id,
        request_payload={"kind": kind} if request_payload is None else request_payload,
        recovery_snapshot=recovery_snapshot,
    )


def expire_run_lease(
    sessions, run_id: str, *, delta_seconds: float = -1.0, now: datetime | None = None
) -> None:
    base = now or datetime.now(timezone.utc)
    with sessions() as db:
        db.query(ChatRun).filter(ChatRun.run_id == run_id).update(
            {"lease_expires_at": base + timedelta(seconds=delta_seconds)}
        )
        db.commit()


def stub_post_run_side_effects(monkeypatch) -> None:
    import core.chat.compaction.post_turn as compaction
    import core.chat.suggestions.after_turn as followups

    monkeypatch.setattr(followups, "spawn_suggestions", lambda **_kwargs: None)
    monkeypatch.setattr(compaction, "spawn_prewarm", lambda **_kwargs: None)
    monkeypatch.setattr(
        "core.workspace.files.artifacts.service.persist_artifacts", lambda *_args, **_kwargs: None
    )


@pytest.fixture(autouse=True)
def _fresh_callback_cache():
    """Each test starts with no remembered callback base."""
    jobs_callback._probed.clear()
    yield
    jobs_callback._probed.clear()


@pytest.fixture(scope="session")
def _job_database_template(tmp_path_factory):
    path = tmp_path_factory.mktemp("jobs") / "template.db"
    file_engine(path).dispose()
    return path


@pytest.fixture
def job_sessions(monkeypatch, tmp_path, _job_database_template):
    """Job database with no owner loop, no monitored jobs and no chat wake-ups.

    A file, so every thread has its own connection as in production: monitors and
    callbacks use the database at the same time, and on one shared connection a commit
    or rollback of either would end the other's transaction.
    """

    async def no_wake(*_args, **_kwargs):
        return None

    path = shutil.copy(_job_database_template, tmp_path / "jobs.db")
    engine = create_engine(
        f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 30}
    )
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(attempts, "SessionLocal", sessions)
    share_factory(monkeypatch, sessions)
    monkeypatch.setattr(jobs_owner.process_state(), "loop", None)
    monkeypatch.setattr(jobs_supervisor.process_state(), "entries", {})
    monkeypatch.setattr(jobs_notifications, "wake_on_finish", no_wake)
    yield sessions
    engine.dispose()


@pytest.fixture
def callback_env(monkeypatch):
    """Apply env changes, then re-read settings the way a fresh process would."""

    def apply(**env):
        for name, value in env.items():
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        monkeypatch.setattr(jobs_callback, "settings", AppSettings())

    return apply
