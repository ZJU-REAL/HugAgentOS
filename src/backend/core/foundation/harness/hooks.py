"""Ordered, explicit and framework-neutral execution hooks."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from types import MappingProxyType
from typing import Any

from core.foundation.harness.events import Event, EventSink, freeze_value
from core.foundation.harness.observation_writer import observation_writer
from core.foundation.harness.usage import (
    AttemptUsage,
    UsageAttempt,
    UsageRecorder,
    record_attempt_batch,
)


class HookStage(str, Enum):
    BEFORE_RUN = "before_run"
    TRANSFORM_CONTEXT = "transform_context"
    AFTER_CONTEXT = "after_context"
    BEFORE_MODEL = "before_model"
    AFTER_MODEL = "after_model"
    BEFORE_TOOL = "before_tool"
    AFTER_TOOL = "after_tool"
    BEFORE_COMPACTION = "before_compaction"
    AFTER_COMPACTION = "after_compaction"
    BEFORE_FINISH = "before_finish"


class DecisionKind(str, Enum):
    CONTINUE = "continue"
    MODIFY = "modify"
    REJECT = "reject"
    PAUSE = "pause"


class FailureMode(str, Enum):
    OPEN = "fail_open"
    CLOSED = "fail_closed"


STAGE_MUTABLE_FIELDS: Mapping[HookStage, frozenset[str]] = MappingProxyType(
    {
        HookStage.BEFORE_RUN: frozenset({"model_selection"}),
        HookStage.TRANSFORM_CONTEXT: frozenset({"messages", "context", "context_items", "tool_choice", "steer_delivery"}),
        # AgentScope reaches on_model_call only after HugAgentOS has assembled and
        # bound the execution manifest. Rewriting provider input here would make
        # the evidence bundle describe different inputs than the real request.
        HookStage.AFTER_CONTEXT: frozenset(),
        HookStage.BEFORE_MODEL: frozenset(),
        HookStage.AFTER_MODEL: frozenset(),
        # AgentScope reaches on_acting after schema and permission checks. A
        # rewrite here would bypass both, so the call is observation-only.
        HookStage.BEFORE_TOOL: frozenset({"ontology_runtime", "context_items", "tool_response"}),
        # Tool results may change only while buffered; run() rejects a rewrite
        # when the adapter has already exposed any result chunks.
        HookStage.AFTER_TOOL: frozenset({"context_items", "tool_result"}),
        # Source history is read-only because the checkpoint watermark/hash
        # must continue to describe exactly the rows being covered.
        HookStage.BEFORE_COMPACTION: frozenset({"budget"}),
        HookStage.AFTER_COMPACTION: frozenset({"replacement"}),
        HookStage.BEFORE_FINISH: frozenset({"pin_file_ids", "continue_run"}),
    }
)


class Deferred:
    """A payload field the bus builds only when a hook reads it.

    The builder runs at most once; its result is frozen and shared by every
    invocation derived from the one that carries it.
    """

    __slots__ = ("_build", "_value")

    def __init__(self, build: Callable[[], Any]) -> None:
        self._build: Callable[[], Any] | None = build
        self._value: Any = None

    def value(self) -> Any:
        if self._build is not None:
            self._value = freeze_value(self._build())
            self._build = None
        return self._value


class InvocationData(Mapping[str, Any]):
    """Read-only stage payload whose deferred fields resolve on first read."""

    __slots__ = ("_fields",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._fields = {
            str(key): value if isinstance(value, Deferred) else freeze_value(value)
            for key, value in data.items()
        }

    def __getitem__(self, key: str) -> Any:
        value = self._fields[key]
        return value.value() if isinstance(value, Deferred) else value

    def __contains__(self, key: object) -> bool:
        return key in self._fields

    def __iter__(self):
        return iter(self._fields)

    def __len__(self) -> int:
        return len(self._fields)

    def __repr__(self) -> str:
        return f"InvocationData({sorted(self._fields)})"

    def overlay(self, patch: Mapping[str, Any]) -> InvocationData:
        """Replace only the patched fields; every other field is shared as-is.

        ``patch`` values must already be frozen (a ``Decision`` freezes its patch).
        """
        merged = InvocationData({})
        merged._fields = {**self._fields, **{str(key): value for key, value in patch.items()}}
        return merged


@dataclass(frozen=True)
class Invocation:
    run_id: str
    stage: HookStage
    operation_name: str
    data: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    # Fields some hook replaced; the adapter writes back exactly these.
    patched_fields: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.data, InvocationData):
            object.__setattr__(self, "data", InvocationData(self.data or {}))

    @classmethod
    def create(
        cls,
        *,
        run_id: str,
        stage: HookStage,
        operation_name: str,
        data: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> Invocation:
        return cls(
            run_id=run_id,
            stage=stage,
            operation_name=operation_name,
            data=InvocationData(data or {}),
            metadata=freeze_value(metadata or {}),
        )

    def patched(self, patch: Mapping[str, Any]) -> Invocation:
        """A successor with ``patch`` applied; only the patched fields are frozen."""
        return self._with_frozen_patch(freeze_value(patch))

    def _with_frozen_patch(self, patch: Mapping[str, Any]) -> Invocation:
        return replace(
            self,
            data=self.data.overlay(patch),
            patched_fields=self.patched_fields | frozenset(str(key) for key in patch),
        )


@dataclass(frozen=True)
class Decision:
    kind: DecisionKind = DecisionKind.CONTINUE
    patch: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ""
    usage: AttemptUsage = field(default_factory=AttemptUsage)

    def __post_init__(self) -> None:
        # Frozen once here; the bus applies it to the invocation without copying again.
        if self.patch:
            object.__setattr__(self, "patch", freeze_value(self.patch))

    @classmethod
    def modify(
        cls,
        patch: Mapping[str, Any],
        *,
        usage: AttemptUsage | None = None,
    ) -> Decision:
        return cls(DecisionKind.MODIFY, patch, usage=usage or AttemptUsage())

    @classmethod
    def reject(cls, reason: str) -> Decision:
        return cls(DecisionKind.REJECT, reason=reason)

    @classmethod
    def pause(cls, reason: str) -> Decision:
        return cls(DecisionKind.PAUSE, reason=reason)


HookHandler = Callable[[Invocation], Decision | Awaitable[Decision] | None]


@dataclass(frozen=True)
class HookSpec:
    name: str
    stage: HookStage
    handler: HookHandler
    priority: int = 100
    timeout_ms: int | None = 1_000
    failure_mode: FailureMode = FailureMode.CLOSED
    mutable_fields: frozenset[str] = field(default_factory=frozenset)


class HookContractError(RuntimeError):
    pass


class HookRejected(RuntimeError):
    pass


class HookPaused(RuntimeError):
    pass


def find_hook_paused(exc: BaseException) -> HookPaused | None:
    """Find a pause request even when TaskGroup wrapped it in an ExceptionGroup."""
    if isinstance(exc, HookPaused):
        return exc
    for nested in getattr(exc, "exceptions", ()):
        found = find_hook_paused(nested)
        if found is not None:
            return found
    return None


@dataclass(frozen=True)
class HookOutcome:
    invocation: Invocation
    decision: Decision
    executed_hooks: tuple[str, ...]


class HookBus:
    """Deterministic hook pipeline with declared mutation and failure policy."""

    def __init__(
        self,
        *,
        event_sink: EventSink | None = None,
        usage_recorder: UsageRecorder | None = None,
    ) -> None:
        self.event_sink = event_sink or EventSink()
        self.usage_recorder = usage_recorder
        # Sorted buckets while assembling; immutable tuples once sealed.
        self._hooks: Mapping[HookStage, Sequence[tuple[int, int, HookSpec]]] = {}
        self._registration_seq = 0
        self._sealed = False

    def register(self, spec: HookSpec) -> None:
        if self._sealed:
            raise HookContractError(f"hook {spec.name} registered after the bus was sealed")
        allowed = STAGE_MUTABLE_FIELDS[spec.stage]
        if not spec.mutable_fields.issubset(allowed):
            invalid = sorted(spec.mutable_fields - allowed)
            raise HookContractError(
                f"hook {spec.name} declares fields outside "
                f"{spec.stage.value}: {invalid}"
            )
        self._registration_seq += 1
        bucket = self._hooks.setdefault(spec.stage, [])  # type: ignore[attr-defined]
        bucket.append((spec.priority, self._registration_seq, spec))
        bucket.sort(key=lambda item: (item[0], item[1]))

    def seal(self) -> None:
        """Freeze the stage inventory once assembly has registered every hook.

        Stages are then answered from immutable tuples, and adapters may rely on
        ``has_hooks`` to skip building payloads for stages nobody observes.
        """
        self._hooks = MappingProxyType({stage: tuple(bucket) for stage, bucket in self._hooks.items()})
        self._sealed = True

    def has_hooks(self, stage: HookStage) -> bool:
        return stage in self._hooks

    def registered_specs(self) -> tuple[HookSpec, ...]:
        """Expose the ordered policy inventory without mutable registry internals."""
        return tuple(spec for stage in HookStage
                     for _, _, spec in self._hooks.get(stage, ()))

    async def _call(self, spec: HookSpec, invocation: Invocation) -> Decision:
        # Synchronous handlers are in-memory policies and run inline: a thread
        # hop plus timeout would let executor saturation reject or skip them.
        # Policies that block on I/O must be async and own their offloading.
        result = spec.handler(invocation)
        if inspect.isawaitable(result):
            # Interactive policies own their timeout and must retain caller cancellation.
            if spec.timeout_ms is None:
                result = await result
            else:
                result = await asyncio.wait_for(result, timeout=max(1, spec.timeout_ms) / 1_000)
        if result is None:
            return Decision()
        if not isinstance(result, Decision):
            raise HookContractError(f"hook {spec.name} returned {type(result).__name__}")
        return result

    async def run(self, invocation: Invocation) -> HookOutcome:
        current = invocation
        executed: list[str] = []
        terminal = Decision()
        hooks = tuple(self._hooks.get(current.stage, ()))
        if not hooks:
            return HookOutcome(current, terminal, ())
        attempts: list[dict[str, Any]] = []
        usage: list[UsageAttempt] = []
        cancellation: asyncio.CancelledError | None = None
        for _, _, spec in hooks:
            started = time.monotonic()
            status = "success"
            decision = Decision()
            try:
                decision = await self._call(spec, current)
                if decision.patch:
                    invalid = set(decision.patch) - set(spec.mutable_fields)
                    if invalid:
                        raise HookContractError(
                            f"hook {spec.name} modified undeclared fields: "
                            f"{sorted(invalid)}"
                        )
                    if "tool_result" in decision.patch and current.data.get("result_exposed"):
                        raise HookContractError("cannot rewrite an exposed tool result")
                    current = current._with_frozen_patch(decision.patch)
                if decision.kind in {DecisionKind.REJECT, DecisionKind.PAUSE}:
                    terminal = decision
            except asyncio.CancelledError as exc:
                status = "cancelled"
                cancellation = exc
            except TimeoutError:
                status = "timeout"
                if spec.failure_mode == FailureMode.CLOSED:
                    terminal = Decision.reject(f"hook {spec.name} timed out")
            except Exception as exc:  # noqa: BLE001
                status = "failed"
                if spec.failure_mode == FailureMode.CLOSED:
                    terminal = Decision.reject(f"hook {spec.name} failed: {exc}")
            latency_ms = int((time.monotonic() - started) * 1_000)
            executed.append(spec.name)
            # The stage event below lists every hook; a usage row adds something only when the
            # hook failed or spent model tokens.
            if status != "success" or decision.usage != AttemptUsage():
                usage.append(UsageAttempt(
                    run_id=current.run_id,
                    kind="hook",
                    operation_name=spec.name,
                    status=status,
                    latency_ms=latency_ms,
                    usage=decision.usage,
                    metadata={"stage": current.stage.value},
                ))
            attempts.append(
                {
                    "hook": spec.name,
                    "status": status,
                    "decision": terminal.kind.value
                    if terminal.kind != DecisionKind.CONTINUE
                    else decision.kind.value,
                    "latency_ms": latency_ms,
                }
            )
            if terminal.kind in {DecisionKind.REJECT, DecisionKind.PAUSE} or cancellation is not None:
                break

        await self._record_stage(current, terminal, executed, attempts, usage)
        if cancellation is not None:
            raise cancellation
        return HookOutcome(current, terminal, tuple(executed))

    async def _record_stage(self, current, terminal, executed, attempts, usage) -> None:
        """Queue one usage batch and one event per stage, not one per hook.

        Both are written by the background observation writer; the stage never
        waits for the database and a failed write cannot change its outcome.
        """
        if usage and self.usage_recorder is not None and current.run_id:
            observation_writer().submit(self.usage_recorder, record_attempt_batch, current.run_id, usage)
        await self.event_sink.publish(
            Event.create(
                run_id=current.run_id,
                event_type="hook_stage_finished",
                phase=current.stage.value,
                payload={
                    "operation_name": current.operation_name,
                    "decision": terminal.kind.value,
                    "executed_hooks": executed,
                    "attempts": attempts,
                },
            )
        )

    async def enforce(self, invocation: Invocation) -> Invocation:
        outcome = await self.run(invocation)
        if outcome.decision.kind == DecisionKind.REJECT:
            raise HookRejected(outcome.decision.reason)
        if outcome.decision.kind == DecisionKind.PAUSE:
            raise HookPaused(outcome.decision.reason)
        return outcome.invocation
