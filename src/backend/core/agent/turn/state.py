"""State of one agent turn, carried through its preparation, streaming and wrap-up."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, ClassVar

from core.agent.assembly.turn_inputs import TurnInputs

if TYPE_CHECKING:
    from core.agent.citations.allocator import AnchorAllocator
    from core.agent.loop.streaming.streaming_agent import StreamingAgent
    from core.agent.turn.memory.session import SessionMemory


@dataclass(frozen=True)
class MemoryScope:
    """Whose memory a turn reads and writes, and whether it may."""

    chat_id: Any = None
    user_id: str = ""
    scope_user_id: str = ""
    workspace_id: str = "default"
    read_enabled: bool = False
    write_enabled: bool = False

    @classmethod
    def from_context(cls, context: dict[str, Any]) -> MemoryScope:
        user_id = str(context.get("user_id", ""))
        return cls(
            chat_id=context.get("chat_id") or context.get("conversation_id"),
            user_id=user_id,
            scope_user_id=str(context.get("memory_scope_user_id", "") or user_id),
            workspace_id=str(context.get("workspace_id", "") or "default"),
            read_enabled=bool(context.get("memory_enabled", False)),
            write_enabled=bool(context.get("memory_write_enabled", False)),
        )


@dataclass
class Turn:
    """What the main agent's turn and a directly addressed sub-agent's turn have in common."""

    is_main: ClassVar[bool] = False
    #: Log event of an error raised while the agent was prepared or streaming.
    error_event: ClassVar[str] = ""

    context: dict[str, Any]
    session_messages: list[dict[str, Any]]
    user_message: str
    #: What the turn has read already, shared by every assembly of its agent.
    inputs: TurnInputs = field(default_factory=TurnInputs)
    #: Set once the turn's MCP clients were released (see ``turn_resources``).
    closed: bool = False
    warnings: list[str] = field(default_factory=list)

    memory: MemoryScope = field(default_factory=MemoryScope)
    session_memory: SessionMemory | None = None

    agent: Any = None
    mcp_clients: list[Any] = field(default_factory=list)
    streaming_agent: StreamingAgent | None = None
    #: The model the agent was built on, and its context window.
    model_name: str = ""
    ctx_window: int = 0

    stream: AsyncIterator | None = None
    #: Audit log the agent's calls belong to; empty when the run itself is the log.
    subagent_log_id: str = ""
    full_response: str = ""
    tool_count: int = 0
    skill_count: int = 0
    displayed_tools: set[str] = field(default_factory=set)
    skill_load_ids: set[str] = field(default_factory=set)
    skill_id_by_tool_id: dict[str, str] = field(default_factory=dict)
    view_text_file_args: dict[str, dict[str, Any]] = field(default_factory=dict)
    anchor_allocator: AnchorAllocator | None = None
    all_citations: list[dict[str, Any]] = field(default_factory=list)

    ontology_runtime: dict[str, Any] = field(default_factory=dict)
    ontology_event_cursor: int = 0
    ontology_trace: list[dict[str, Any]] = field(default_factory=list)
    review_task: asyncio.Task | None = None
    review_owner: str | None = None

    def bind_ontology_runtime(self) -> dict[str, Any]:
        """The request's ontology runtime, created in its context when it has none."""
        runtime = self.context.get("ontology_runtime")
        if not isinstance(runtime, dict):
            runtime = self.context["ontology_runtime"] = {}
        self.ontology_runtime = runtime
        return runtime

    def take_ontology_events(self) -> list[dict[str, Any]]:
        """Copies of the governance events published since the last call."""
        events = self.ontology_runtime.get("runtime_events", [])
        pending = [dict(event) for event in events[self.ontology_event_cursor :]]
        self.ontology_event_cursor += len(pending)
        return pending


@dataclass
class MainTurn(Turn):
    is_main = True
    error_event = "stream_workflow_error"

    last_plan: dict[str, Any] | None = None
    plan_wrapped_up: bool = False
    #: The sub-agents the user may call, and those the chat mode leaves in view.
    available_subagents: list[dict[str, Any]] = field(default_factory=list)
    visible_subagents: list[dict[str, Any]] = field(default_factory=list)
    mentioned_ids: list[str] = field(default_factory=list)
    #: The one the user handed this turn to, by command or by picking it.
    delegated_to: str = ""


@dataclass
class DirectTurn(Turn):
    """A dedicated chat with one sub-agent, or a sub-agent run started by a command."""

    error_event = "subagent_stream_error"

    agent_id: str = ""
    user_agent: Any = None
