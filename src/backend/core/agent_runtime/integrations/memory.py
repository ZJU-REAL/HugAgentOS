"""Memory retrieval for a turn: background recall, frozen memory block, and post-turn saving."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Optional

from core.agent_runtime.integrations import memory_state
from core.config.settings import settings
from core.memory import profile
from core.memory.context import MemoryContext
from core.memory.retrieval_types import MemoryRetrievalResult
from core.memory.service import retrieve_memories_structured

logger = logging.getLogger(__name__)


async def launch_memory_retrieval(
    user_id: str, user_message: str, memory_enabled: bool, *,
    workspace_id: str = "default", budget_ms: Optional[int] = None,
) -> Optional[asyncio.Task]:
    if not memory_enabled or not user_id:
        return None
    effective_budget = (budget_ms if budget_ms is not None else settings.memory.retrieval_budget_ms) / 1000.0

    async def _fetch() -> Optional[MemoryRetrievalResult]:
        try:
            return await retrieve_memories_structured(
                user_id=user_id, query=user_message, workspace_id=workspace_id, timeout_s=None,
            )
        except Exception as exc:
            logger.warning("[memory] retrieval failed: %s", exc)
            return MemoryRetrievalResult.degraded_result("orchestration_error")

    return track_memory_retrieval(asyncio.create_task(_fetch()), budget_s=effective_budget)


def as_result(value: object) -> Optional[MemoryRetrievalResult]:
    return value if isinstance(value, MemoryRetrievalResult) else None


def track_memory_retrieval(task: asyncio.Task, *, budget_s: Optional[float] = None) -> asyncio.Task:
    state = memory_state.process_state()
    state.retrieval_states[task] = "running"
    if budget_s is not None:
        state.retrieval_budgets[task] = max(0.0, budget_s)

    def _finished(done: asyncio.Task) -> None:
        st = memory_state.process_state()
        previous = st.retrieval_states.get(done)
        if done.cancelled():
            st.retrieval_states[done] = "cancelled"
            return
        try:
            value = done.result()
        except Exception:
            st.retrieval_states[done] = "failed"
            return
        if (result := as_result(value)) is not None:
            set_last_retrieval(done, result)
        st.retrieval_states[done] = "completed_after_timeout" if previous == "timed_out_running" else "completed"

    task.add_done_callback(_finished)
    return task


def get_retrieval_state(task: Optional[asyncio.Task]) -> Optional[str]:
    return None if task is None else memory_state.process_state().retrieval_states.get(task)


def set_last_retrieval(task: asyncio.Task, result: MemoryRetrievalResult) -> None:
    try:
        memory_state.process_state().last_retrieval[task] = result
    except TypeError:  # pragma: no cover
        pass


def get_last_retrieval(task: Optional[asyncio.Task]) -> Optional[MemoryRetrievalResult]:
    if task is None:
        return None
    try:
        return memory_state.process_state().last_retrieval.get(task)
    except TypeError:  # pragma: no cover
        return None


@dataclass(frozen=True)
class FrozenMemoryBlock:
    text: str
    settled: bool


async def build_frozen_memory_block(
    user_id: str, workspace_id: str, memory_task: Optional[asyncio.Task], *, memory_enabled: bool = True,
) -> FrozenMemoryBlock:
    """Assemble the session-frozen memory block (L1 Profile + L2 Fact top-K)."""
    if not memory_enabled:
        return FrozenMemoryBlock(text="", settled=False)

    profile_md = ""
    if user_id:
        try:
            profile_md = await profile.get(user_id, workspace_id)
        except Exception as exc:
            logger.warning("[memory] profile fetch failed user=%s ws=%s: %s", user_id, workspace_id, exc)

    fact_text, fact_settled = "", True
    if memory_task is not None:
        fact_settled = False
        try:
            wait_s = memory_state.process_state().retrieval_budgets.get(
                memory_task, max(0.1, settings.memory.retrieval_budget_ms / 1000.0)
            )
            fact_result = as_result(await asyncio.wait_for(asyncio.shield(memory_task), timeout=wait_s))
            fact_text = fact_result.to_text() if fact_result is not None else ""
            fact_settled = fact_result is not None and not fact_result.degraded
            if fact_result is not None:
                set_last_retrieval(memory_task, fact_result)
        except asyncio.TimeoutError:
            if not memory_task.done():
                memory_state.process_state().retrieval_states[memory_task] = "timed_out_running"
            logger.info("[memory] fact retrieval still running past wait window, skipping injection")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[memory] fact retrieval await failed: %s", exc)

    if not profile_md and not fact_text:
        return FrozenMemoryBlock(text="", settled=fact_settled)

    parts: list[str] = ["## 关于当前用户的已知背景（会话开始时冻结）"]
    if profile_md:
        parts.extend(["", "### 用户档案（Profile）", profile_md.strip()])
    if fact_text:
        stripped = fact_text
        for heading in ("## 关于该用户的已知背景信息（来自历史会话记忆）", "## 用户相关实体关系"):
            stripped = stripped.replace(heading, "")
        parts.extend(["", "### 相关历史记忆（Fact Top-K）", stripped.strip()])
    block = "\n".join(parts).strip()
    logger.info(
        "[memory] frozen block built user=%s ws=%s chars=%d profile=%d facts=%d settled=%s",
        user_id, workspace_id, len(block), len(profile_md or ""), len(fact_text or ""), fact_settled,
    )
    return FrozenMemoryBlock(text=block, settled=fact_settled)


def save_memories_background(
    user_id: str, user_message: str, full_response: str, write_enabled: bool, *,
    workspace_id: str = "default", chat_id: Optional[str] = None,
    scope_user_id: Optional[str] = None, message_id: Optional[str] = None,
) -> None:
    """Schedule post-response memory extraction if write_enabled is True."""
    if not (write_enabled and full_response and user_id):
        report_no_memory_writes(message_id)
        return
    try:
        from core.memory.pipeline import schedule_post_response_tasks
    except Exception as exc:
        logger.warning("[memory] pipeline unavailable, skipping save: %s", exc)
        report_no_memory_writes(message_id)
        return
    ctx = MemoryContext(
        user_id=user_id, workspace_id=workspace_id, chat_id=chat_id,
        write_enabled=write_enabled, scope_user_id=scope_user_id, message_id=message_id,
    )
    try:
        schedule_post_response_tasks(ctx, user_message, full_response)
    except Exception as exc:
        logger.warning("[memory] schedule_post_response_tasks failed: %s", exc)
        report_no_memory_writes(message_id, failed=True)


def report_no_memory_writes(message_id: Optional[str], *, failed: bool = False) -> None:
    if not message_id:
        return
    try:
        from core.evolution.settlement.settlement_runner import report_memory_writes

        report_memory_writes(message_id, items=[], failed=failed)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] settlement report skipped: %s", exc)
