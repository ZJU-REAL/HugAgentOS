"""Deliver queued user instructions at neutral tool and context boundaries."""

import asyncio
import time

from core.agent.constants import INTERRUPTED_BY_META_KEY, INTERRUPTED_BY_STEER
from core.chat.steering import service as steer_service
from core.chat.steering.queue import SteerQueue
from core.foundation.db.threads import run_db
from core.foundation.harness.constants import POLICY_NEVER
from core.foundation.harness.events import thaw_value
from core.foundation.harness.hooks import Decision, DecisionKind, HookSpec, HookStage
from core.foundation.infra import change_signal
from core.foundation.infra.logging import get_logger

logger = get_logger(__name__)


def render_steer(messages, *, interrupted):
    """The injected text for one boundary's instructions (one or many)."""
    suffix = (
        "请立即按这条新指令调整后续计划；不要继续已经被中止的旧工具调用。"
        if interrupted
        else "请立即按这条新指令调整后续计划；上一轮工具结果已经完成，可按需使用。"
    )
    return "[用户在当前执行中追加的新指令]\n" + "\n\n".join(messages) + "\n" + suffix


TOOL_NOT_STARTED_NOTICE = "用户追加了新指令；本工具调用已在执行前中止，等待模型按新指令重新规划。"


class SteeringHook:
    """``interrupt_tools=True`` rejects tool calls that have not started yet and
    (through ``wait_for_steer``) lets the executor cancel one that is already
    running once a steer arrives. ``interrupt_tools=False`` lets issued tool
    calls run; new input waits for the next reasoning boundary. ``take_batch=True`` leases every pending steer
    at once (``take_pending`` then returns a list) and injects them as one item;
    the delivery carries them under ``batch`` so they are acknowledged together.

    The default source is the durable steer queue, which announces every accept
    (:mod:`core.foundation.infra.change_signal`): the hook asks the queue at its first
    boundary and afterwards only when a steer was announced for the run, or a
    lease it saw another claimer hold runs out. An injected ``take_pending`` is
    a source without announcements and is asked at every boundary.
    """

    def __init__(
        self,
        take_pending=None,
        acknowledge=None,
        *,
        interrupt_tools=True,
        take_batch=False,
        render=render_steer,
        claimable_in=None,
    ):
        self.take_pending = take_pending
        self.acknowledge = acknowledge
        self.interrupt_tools = interrupt_tools
        self.take_batch = take_batch
        self.render = render
        self.claimable_in = claimable_in
        self.lock = asyncio.Lock()
        self.delivery = None
        self.interrupted = False
        self._gate = None

    def _gate_for(self, run_id):
        if self._gate is None or self._gate.run_id != run_id:
            self._gate = _SteerGate(run_id, self.claimable_in)
        return self._gate

    async def poll(self, run_id):
        if self.delivery is None and run_id:
            gate = None
            if self.take_pending is None:
                gate = self._gate_for(run_id)
                if not await gate.ready():
                    return None
            if self.take_batch:
                take = self.take_pending or steer_service.take_pending_steers
                self.delivery = _batch_delivery(await take(run_id))
            else:
                take = self.take_pending or steer_service.take_pending_steer
                self.delivery = await take(run_id)
            if gate is not None:
                # More may wait (batch limits, one-at-a-time claims, a lost race):
                # the next boundary looks again.
                gate.rearm()
        return self.delivery

    async def wait_for_steer(self, run_id):
        """Return once a steer waits for ``run_id``; the running tool is then
        cancelled by the executor. The steer itself is leased later, at the
        reasoning boundary, so a cancelled tool never loses the instruction."""
        gate = self._gate_for(run_id)
        while True:
            async with self.lock:
                seen = gate.signal.version
                try:
                    pending = self.delivery is not None or await gate.ready()
                    deadline = gate.lease_lapses_at
                except Exception:  # noqa: BLE001 - a status read must not fail the tool
                    logger.debug("steer check failed run=%s", run_id, exc_info=True)
                    # Look again on the next announcement; the next boundary looks anyway.
                    pending, deadline = False, None
                if pending:
                    self.interrupted = True
                    return
            await gate.signal.wait(seen, deadline=deadline)

    async def before_tool(self, invocation):
        if not self.interrupt_tools:
            return Decision()
        async with self.lock:
            if not await self.poll(invocation.run_id):
                return Decision()
            self.interrupted = True
        notice = TOOL_NOT_STARTED_NOTICE
        return Decision(
            DecisionKind.REJECT,
            patch={
                "tool_response": {
                    "state": "interrupted",
                    "content": [{"type": "text", "text": notice}],
                    "metadata": {INTERRUPTED_BY_META_KEY: INTERRUPTED_BY_STEER},
                }
            },
            reason=notice,
        )

    async def transform(self, invocation):
        if invocation.operation_name != "agent_reasoning":
            return Decision()
        async with self.lock:
            delivery = await self.poll(invocation.run_id)
            items = (delivery or {}).get("batch") or [delivery or {}]
            messages = [m for m in (str(i.get("message") or "").strip() for i in items) if m]
            if not messages:
                self.delivery = None
                self.interrupted = False
                return Decision()
            item = dict(
                content=self.render(messages, interrupted=self.interrupted),
                kind="steer",
                origin="user:steer",
                trust="user",
                priority=950,
                token_budget=4000,
                truncation_policy=POLICY_NEVER,
            )
            return Decision.modify(
                {
                    "context_items": [*invocation.data.get("context_items", ()), item],
                    "steer_delivery": delivery,
                }
            )

    async def applied(self, invocation):
        delivery = invocation.data.get("steer_delivery")
        if delivery is None:
            return Decision()
        # Called only after the framework has appended the context successfully.
        async with self.lock:
            if self.acknowledge is not None:
                await self.acknowledge(thaw_value(delivery))
            self.delivery = None
            self.interrupted = False
        return Decision()

    def specs(self):
        return (
            HookSpec(
                "user_steering_admission",
                HookStage.BEFORE_TOOL,
                self.before_tool,
                priority=100,
                timeout_ms=30000,
                mutable_fields=frozenset({"tool_response"}),
            ),
            HookSpec(
                "user_steering_context",
                HookStage.TRANSFORM_CONTEXT,
                self.transform,
                priority=100,
                timeout_ms=30000,
                mutable_fields=frozenset({"context_items", "steer_delivery"}),
            ),
            HookSpec(
                "user_steering_applied",
                HookStage.AFTER_CONTEXT,
                self.applied,
                priority=100,
                timeout_ms=30000,
            ),
        )


def _batch_delivery(items):
    """One delivery for a leased batch: the first item's identity, every item
    under ``batch``, and the raw messages joined for the persisted user turn."""
    items = [dict(item) for item in (items or []) if item]
    if not items:
        return None
    message = "\n\n".join(m for m in (str(i.get("message") or "").strip() for i in items) if m)
    return {**items[0], "message": message, "batch": items}


async def _queue_claimable_in(run_id):
    """Seconds until a steer for ``run_id`` can be claimed from the durable queue."""
    # The steer adapter's session factory: the one every other queue call uses.
    return await run_db(SteerQueue(steer_service.SessionLocal).claimable_in, run_id)


class _SteerGate(change_signal.Gate):
    """When one hook must ask the steer queue for ``run_id``.

    ``ready()`` answers from the last look while nothing changed; it looks
    again (one read) on the first call, after the run's signal moved, after
    ``rearm()``, or once a lease another claimer holds has run out.
    """

    def __init__(self, run_id, claimable_in=None):
        super().__init__(change_signal.steer_key(run_id))
        self.run_id = run_id
        self._claimable_in = claimable_in or _queue_claimable_in
        self._ready = False
        self.lease_lapses_at = None

    def rearm(self):
        super().rearm()
        self._ready = False

    async def ready(self):
        if self.lease_lapses_at is not None and time.monotonic() >= self.lease_lapses_at:
            super().rearm()
        version = self.moved()
        if version is None:
            return self._ready
        delay = await self._claimable_in(self.run_id)
        self.settle(version)
        self._ready = delay is not None and delay <= 0
        self.lease_lapses_at = time.monotonic() + delay if delay else None
        return self._ready
