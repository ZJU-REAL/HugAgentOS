"""State owned by one chat worker; persistence callbacks share this exact turn."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from core.chat.runtime.inflight_draft import InflightDraft

if TYPE_CHECKING:
    from core.chat.tool_log import SegmentRecorder
    from core.runs.events.writer import EventOffsets
    from core.runs.journal import RunJournal


@dataclass
class TurnState:
    chat_id: str
    context: dict[str, Any]
    message_id: str
    model_name: str
    run_id: str
    user_id: str
    stopped: bool = False
    inflight_interval_s: float = 2.0
    emit: Callable[[dict[str, Any]], Awaitable[Any]] | None = None
    # Held while a chunk changes the turn and while a checkpoint captures it.
    state_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    draft: InflightDraft = field(default_factory=InflightDraft)
    # 模型回放用的规范记录：每个模型响应、每个工具结果按发生顺序各记一条
    # （core/llm/runtime/model_steps.py）；正文 / 思考 / 工具卡只是给界面看的投影。
    model_steps: list[dict[str, Any]] = field(default_factory=list)
    # 本轮已开的思考块；跨轮（工具调用边界）置 None 强制另起一块，否则正文出现后
    # 每一轮的思考都会并进同一块里无限膨胀。
    round_block: dict[str, Any] | None = None
    run_started_monotonic: float = 0.0
    segments: SegmentRecorder | None = None
    # 思考单独存 thinking 列，不拼进 full_response：拼进去会把正文顶出 content 的长度
    # 上限，截断切掉闭合标签后整段思考会漏成正文。
    thinking_log: list[dict[str, Any]] = field(default_factory=list)
    thinking_parts: list[str] = field(default_factory=list)
    compaction_budget_inputs: dict[str, Any] = field(default_factory=dict)
    current_chat_seq: int | None = None
    current_message_id: str = ""
    full_response: str = ""
    journal: RunJournal | None = None
    latest_user_message: str = ""
    lease_task: asyncio.Task | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    offsets: EventOffsets | None = None
    owner: str = ""
    tool_calls_log: list[dict[str, Any]] = field(default_factory=list)
