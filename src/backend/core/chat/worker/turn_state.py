"""What a chat turn starts from, and the state its worker owns while it runs."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping, Optional

from core.chat.messages.tool_log import SegmentRecorder
from core.chat.worker.reply.inflight_draft import InflightDraft

if TYPE_CHECKING:
    from core.runs.events.writer import EventOffsets
    from core.runs.journal.run_journal import RunJournal


@dataclass(frozen=True)
class TurnTarget:
    """The accepted run a worker executes and the assistant row it writes."""

    run_id: str
    chat_id: str
    user_id: str
    message_id: str
    assistant_chat_seq: Optional[int] = None


@dataclass
class TurnInput:
    """What the workflow of one turn reads. A replacement worker starts from the stored form."""

    session_messages: list[dict[str, Any]]
    effective_user_message: str
    raw_user_message: str
    context: dict[str, Any]
    model_name: Optional[str] = None

    def recovery_snapshot(self) -> dict[str, Any]:
        """``chat_runs.recovery_snapshot`` of a turn that has not reached the model yet."""
        return {
            "kind": "chat",
            "worker_args": {
                "session_messages": self.session_messages,
                "effective_user_message": self.effective_user_message,
                "raw_user_message": self.raw_user_message,
                "context": self.context,
                "model_name": self.model_name,
            },
        }

    @classmethod
    def stored(cls, args: Mapping[str, Any], *, context: dict[str, Any]) -> "TurnInput":
        """From a snapshot's ``worker_args``; the caller has validated *context*."""
        return cls(
            session_messages=list(args.get("session_messages") or []),
            effective_user_message=str(args.get("effective_user_message") or ""),
            raw_user_message=str(args.get("raw_user_message") or ""),
            context=context,
            model_name=str(args["model_name"]) if args.get("model_name") else None,
        )


@dataclass
class TurnState:
    """A turn while its worker runs it: who owns it, and what it has produced so far."""

    run_id: str
    chat_id: str
    user_id: str
    # The assistant message the run was admitted with; a steer moves on to another one.
    message_id: str
    current_message_id: str
    current_chat_seq: int | None
    context: dict[str, Any]
    model_name: str | None
    latest_user_message: str

    # ── Ownership and events; ``opening`` fills these in before the first event.
    owner: str = ""
    journal: RunJournal | None = None
    lease_lost: asyncio.Event = field(default_factory=asyncio.Event)
    lease_task: asyncio.Task | None = None
    offsets: EventOffsets | None = None
    emit: Callable[..., Awaitable[None]] | None = None
    # Starts another run's worker; the worker sets it, as completion hands over to a successor.
    start_worker: Callable[..., None] | None = None
    run_started_monotonic: float = 0.0
    # Another worker finished the run: this one must not go on.
    stopped: bool = False

    # ── The answer so far.
    full_response: str = ""
    # 思考单独存 thinking 列，不拼进 full_response：拼进去会把正文顶出 content 的长度
    # 上限，截断切掉闭合标签后整段思考会漏成正文。
    thinking_log: list[dict[str, Any]] = field(default_factory=list)
    thinking_parts: list[str] = field(default_factory=list)
    # 本轮已开的思考块；跨轮（工具调用边界）置 None 强制另起一块，否则正文出现后
    # 每一轮的思考都会并进同一块里无限膨胀。
    round_block: dict[str, Any] | None = None
    tool_calls_log: list[dict[str, Any]] = field(default_factory=list)
    # 模型回放用的规范记录：每个模型响应、每个工具结果按发生顺序各记一条
    # （core/agent/context/model_steps.py）；正文 / 思考 / 工具卡只是给界面看的投影。
    model_steps: list[dict[str, Any]] = field(default_factory=list)
    # 正文 / 思考 / 工具卡片的先后，在它们产生的那一刻就记下来，落进
    # metadata.segments；刷新后照着渲染，不做任何反推。
    segments: SegmentRecorder = field(default_factory=SegmentRecorder)
    compaction_budget_inputs: dict[str, Any] = field(default_factory=dict)

    # ── Saving it while it streams.
    draft: InflightDraft = field(default_factory=InflightDraft)
    # Held while a chunk changes the turn and while a checkpoint captures it.
    state_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    checkpoint_interval_s: float = 2.0

    @classmethod
    def of(cls, target: TurnTarget, turn_input: TurnInput) -> "TurnState":
        return cls(
            run_id=target.run_id,
            chat_id=target.chat_id,
            user_id=target.user_id,
            message_id=target.message_id,
            current_message_id=target.message_id,
            current_chat_seq=target.assistant_chat_seq,
            context=turn_input.context,
            model_name=turn_input.model_name,
            latest_user_message=turn_input.raw_user_message,
        )

    @property
    def has_output(self) -> bool:
        """Whether the current assistant message has anything to store."""
        return bool(
            self.full_response or self.tool_calls_log or self.model_steps or self.thinking_log
        )

    @property
    def duration_ms(self) -> int:
        """How long this worker has been on the turn (``extra_data.duration_ms``)."""
        return int((time.monotonic() - self.run_started_monotonic) * 1000)
