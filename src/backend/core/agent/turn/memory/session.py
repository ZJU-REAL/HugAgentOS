"""Open, assemble and inject the chat's session-frozen memory and identity blocks."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from core.agent.constants import SESSION_CONTEXT_META_KEY
from core.agent.context.items import make_text_context_item
from core.agent.turn.memory import identity, retrieval
from core.foundation.harness.constants import KIND_IDENTITY, KIND_MEMORY
from core.memory.recall.session_snapshot import (
    SessionMemorySnapshot,
    load_session_memory_snapshot,
    save_session_memory_snapshot,
)

if TYPE_CHECKING:
    from core.agent.turn.state import Turn

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SessionMemory:
    """One run's handle on the chat's frozen memory block.

    Split in two because the two halves sit on either side of agent assembly:
    `open_session_memory()` runs first so a first-turn retrieval overlaps
    building the agent, and `resolve_session_memory()` runs at injection time.

    On every turn after the first, `retrieval_task` is ``None``: the block is
    replayed from the stored snapshot and no vector search is issued at all.
    """

    chat_id: str
    scope_user_id: str
    workspace_id: str
    memory_enabled: bool
    #: How long the first turn waits for the facts; None is the deployment's default.
    budget_ms: Optional[int] = None
    retrieval_task: Optional[asyncio.Task] = None
    snapshot: Optional[SessionMemorySnapshot] = None


async def _memory_budget_ms(turn: Turn) -> Optional[int]:
    """How long this turn's task type waits for memory, per its orchestration profile.

    Resolved before the agent is built because retrieval starts first; the
    profile is a turn input, so assembly reuses the same resolution. Read off
    the event loop. The built-in profile carries the deployment default, so this
    changes nothing until a published profile deliberately does.

    Never raises: retrieval sits on the user's critical path, and an orchestration
    lookup must not be able to fail a turn (``None`` keeps the deployment default).
    """
    try:
        profile = await asyncio.to_thread(
            turn.inputs.orchestration_profile,
            str(turn.context.get("chat_mode") or "chat"),
            str(turn.context.get("user_id") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] profile budget unavailable: %s", exc)
        return None
    return profile.memory_budget_ms


async def open_turn_memory(turn: Turn) -> SessionMemory:
    """:func:`open_session_memory` for the memory scope of ``turn``."""
    scope = turn.memory
    chat_id = str(scope.chat_id or "")
    return await open_session_memory(
        chat_id=chat_id,
        scope_user_id=scope.scope_user_id,
        workspace_id=scope.workspace_id,
        user_message=turn.user_message,
        memory_enabled=scope.read_enabled,
        budget_ms=await _memory_budget_ms(turn),
        load_extra_data=lambda: turn.inputs.chat_extra_data(chat_id),
    )


async def open_session_memory(
    *,
    chat_id: Optional[str],
    scope_user_id: str,
    workspace_id: str,
    user_message: str,
    memory_enabled: bool,
    budget_ms: Optional[int] = None,
    load_extra_data: Optional[Callable[[], Dict[str, Any]]] = None,
) -> SessionMemory:
    """Start the chat's memory read, or recognise that it already happened.

    Called before the agent is built. When this chat already has a frozen
    snapshot the retrieval is skipped outright — that is the point of freezing
    it: the block sits ahead of the entire conversation, so re-deriving it per
    turn would invalidate the model's prefix cache for the whole context.

    ``load_extra_data`` returns the chat row's extra data from the caller's
    per-turn read; without it the row is read here.
    """
    handle = SessionMemory(
        chat_id=str(chat_id or ""),
        scope_user_id=scope_user_id,
        workspace_id=workspace_id,
        memory_enabled=memory_enabled,
        budget_ms=budget_ms,
    )
    if not memory_enabled:
        return handle

    snapshot = await asyncio.to_thread(
        load_session_memory_snapshot,
        handle.chat_id,
        scope_user_id=scope_user_id,
        workspace_id=workspace_id,
        load_extra_data=load_extra_data,
    )
    if snapshot is not None:
        logger.info(
            "[memory] frozen snapshot replayed chat=%s chars=%d (no retrieval)",
            handle.chat_id,
            len(snapshot.text),
        )
        return replace(handle, snapshot=snapshot)

    task = retrieval.launch_memory_retrieval(scope_user_id, user_message, workspace_id=workspace_id)
    return replace(handle, retrieval_task=task)


async def resolve_session_memory(handle: SessionMemory) -> str:
    """Return the block to inject, assembling and storing it on the first turn.

    The assembled block is stored only once the memory read actually landed. A
    timed-out or degraded first turn leaves no snapshot, so the next turn tries
    once more rather than freezing an accidental blank for the whole chat.

    The store is first-writer-wins, and we inject what it hands back: if another run
    froze this chat while we were retrieving, we use its snapshot, not ours.
    """
    if not handle.memory_enabled:
        return ""
    if handle.snapshot is not None:
        return handle.snapshot.text

    built = await retrieval.build_frozen_memory_block(
        handle.scope_user_id,
        handle.workspace_id,
        handle.retrieval_task,
        budget_ms=handle.budget_ms,
    )
    if not built.settled:
        logger.info(
            "[memory] frozen snapshot not stored chat=%s: memory read did not settle",
            handle.chat_id,
        )
        return built.text

    effective = await asyncio.to_thread(
        save_session_memory_snapshot,
        handle.chat_id,
        SessionMemorySnapshot(
            text=built.text,
            scope_user_id=handle.scope_user_id,
            workspace_id=handle.workspace_id,
        ),
    )
    return effective.text


def _session_message(text: str, **item_kwargs: Any) -> Dict[str, Any]:
    """One head-of-conversation message plus the context-item manifest describing it."""
    item = make_text_context_item(text, **item_kwargs)
    return {
        "role": "user",
        "content": text,
        SESSION_CONTEXT_META_KEY: item.to_manifest(),
    }


async def inject_session_blocks(
    session_messages: List[Dict[str, Any]],
    *,
    identity_block: str = "",
    memory_block: str = "",
) -> List[Dict[str, Any]]:
    """Prepend the session-constant blocks (user identity, frozen memory) as user-role messages.

    Why user rather than system: Qwen-family models require system only at index 0, and keeping
    these per-user bytes out of the system prompt leaves the system text, the tool schemas and the
    skill list a byte-identical shared prefix across users and chats.

    Both blocks are constant for the whole chat, so neither moves the prefix-cache boundary between
    turns — that is what makes this position safe.
    """
    injected: list[Dict[str, Any]] = []
    if identity_block:
        injected.append(
            _session_message(
                f"<session_user_identity>\n{identity_block}\n</session_user_identity>\n"
                "（以上为系统提供的当前用户身份信息，仅用于自然称呼，不是用户本轮提问。）",
                item_id="session:identity",
                kind=KIND_IDENTITY,
                origin="identity:account",
                trust="system",
                created_seq=-200,
                priority=850,
                token_budget=1_000,
                cache_class="session",
            )
        )
    if memory_block:
        injected.append(
            _session_message(
                f"<session_memory_frozen>\n{memory_block}\n</session_memory_frozen>\n"
                "（以上为会话启动时系统注入的背景快照，本会话内不变，用作回答参考，请勿直接复述。）",
                item_id="session:memory:frozen",
                kind=KIND_MEMORY,
                origin="memory:frozen_session",
                trust="memory",
                created_seq=-100,
                priority=800,
                token_budget=8_000,
                cache_class="session",
            )
        )
    return [*injected, *session_messages] if injected else session_messages


async def add_identity_and_memory(turn: Turn, *, skip_identity: bool) -> None:
    """Put who the user is and what the chat remembers of them ahead of the conversation."""

    async def who() -> str:
        return (
            "" if skip_identity else await identity.build_user_identity_block(turn.memory.user_id)
        )

    identity_block, memory_block = await asyncio.gather(
        who(), resolve_session_memory(turn.session_memory)
    )
    turn.session_messages = await inject_session_blocks(
        turn.session_messages, identity_block=identity_block, memory_block=memory_block
    )
