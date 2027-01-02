"""Memory retrieval for a turn: background recall, frozen memory block, and post-turn saving."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Optional

from core.evolution.settlement import settlement_runner
from core.foundation.config.settings import settings
from core.memory.context import MemoryContext
from core.memory.profile import service as profile
from core.memory.recall.retrieve import retrieve_memories_structured
from core.memory.recall.types import MemoryRetrievalResult
from core.memory.writing import pipeline

logger = logging.getLogger(__name__)


def launch_memory_retrieval(
    user_id: str, user_message: str, *, workspace_id: str = "default"
) -> Optional[asyncio.Task]:
    """Start recalling facts for the message; the task's result also serves as evidence later.

    It runs on when the first turn stops waiting for it (:func:`build_frozen_memory_block`).
    """
    if not user_id:
        return None

    async def fetch() -> Optional[MemoryRetrievalResult]:
        try:
            return await retrieve_memories_structured(
                user_id=user_id, query=user_message, workspace_id=workspace_id
            )
        except Exception as exc:
            logger.warning("[memory] retrieval failed: %s", exc)
            return MemoryRetrievalResult.degraded_result("orchestration_error")

    return asyncio.create_task(fetch())


def get_last_retrieval(task: Optional[asyncio.Task]) -> Optional[MemoryRetrievalResult]:
    """What the task recalled; None while it runs or when it did not finish."""
    if task is None or not task.done() or task.cancelled() or task.exception() is not None:
        return None
    result = task.result()
    return result if isinstance(result, MemoryRetrievalResult) else None


@dataclass(frozen=True)
class FrozenMemoryBlock:
    text: str
    settled: bool


async def build_frozen_memory_block(
    user_id: str,
    workspace_id: str,
    memory_task: Optional[asyncio.Task],
    *,
    budget_ms: Optional[int] = None,
) -> FrozenMemoryBlock:
    """Assemble the session-frozen memory block (L1 Profile + L2 Fact top-K).

    Waits at most ``budget_ms`` for the facts (the deployment's default when None).
    """
    profile_md = ""
    if user_id:
        try:
            profile_md = await profile.get(user_id, workspace_id)
        except Exception as exc:
            logger.warning(
                "[memory] profile fetch failed user=%s ws=%s: %s", user_id, workspace_id, exc
            )

    fact_text, fact_settled = "", True
    if memory_task is not None:
        fact_settled = False
        try:
            wait_ms = settings.memory.retrieval_budget_ms if budget_ms is None else budget_ms
            await asyncio.wait_for(asyncio.shield(memory_task), timeout=max(0, wait_ms) / 1000)
            if (facts := get_last_retrieval(memory_task)) is not None:
                fact_text, fact_settled = facts.to_text(), not facts.degraded
        except asyncio.TimeoutError:
            logger.info(
                "[memory] fact retrieval still running past wait window, skipping injection"
            )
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
        user_id,
        workspace_id,
        len(block),
        len(profile_md or ""),
        len(fact_text or ""),
        fact_settled,
    )
    return FrozenMemoryBlock(text=block, settled=fact_settled)


def save_memories_background(
    user_id: str,
    user_message: str,
    full_response: str,
    write_enabled: bool,
    *,
    workspace_id: str = "default",
    chat_id: Optional[str] = None,
    scope_user_id: Optional[str] = None,
    message_id: Optional[str] = None,
) -> None:
    """Schedule post-response memory extraction if write_enabled is True."""
    if not (write_enabled and full_response and user_id):
        report_no_memory_writes(message_id)
        return
    ctx = MemoryContext(
        user_id=user_id,
        workspace_id=workspace_id,
        chat_id=chat_id,
        write_enabled=write_enabled,
        scope_user_id=scope_user_id,
        message_id=message_id,
    )
    try:
        pipeline.schedule_post_response_tasks(ctx, user_message, full_response)
    except Exception as exc:
        logger.warning("[memory] schedule_post_response_tasks failed: %s", exc)
        report_no_memory_writes(message_id, failed=True)


def report_no_memory_writes(message_id: Optional[str], *, failed: bool = False) -> None:
    if not message_id:
        return
    try:
        settlement_runner.report_memory_writes(message_id, items=[], failed=failed)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] settlement report skipped: %s", exc)
