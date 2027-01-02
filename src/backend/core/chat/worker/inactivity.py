"""End a turn whose workflow has gone silent."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, AsyncIterator, Callable

import core.agent.interaction.human_interaction as human_interaction
from core.foundation.infra.exceptions import FirstResponseTimeoutError

_FIRST_RESPONSE_KINDS = frozenset(
    {
        "tool_call_start",
        "tool_call_delta",
        "tool_call",
        "tool_result",
        "tool_pending",
        "file_confirm",
        "plan_update",
        "compaction_progress",
    }
)


async def with_inactivity_timeout(
    aiter: AsyncIterator[Any],
    timeout: float,
    *,
    is_activity: Callable[[Any], bool] | None = None,
    first_response_timeout: float | None = None,
):
    """Yield from an async iterator while enforcing inactivity and optional first-response deadlines."""
    activity_check = is_activity or (lambda _: True)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    first_deadline = (
        loop.time() + first_response_timeout if first_response_timeout is not None else None
    )

    def timeout_error() -> TimeoutError:
        if first_deadline is not None and loop.time() >= first_deadline:
            return FirstResponseTimeoutError()
        return TimeoutError(f"工作流 {timeout:.0f}s 内无有效输出，已判定为卡死并中止")

    while True:
        effective = min(deadline, first_deadline) if first_deadline is not None else deadline
        remaining = effective - loop.time()
        if remaining <= 0:
            with contextlib.suppress(Exception):
                await aiter.aclose()  # type: ignore[attr-defined]
            raise timeout_error()
        try:
            # A deadline on this task, not a task per chunk (wait_for). The
            # workflow runs in its own producer task (compaction_stream), so
            # stepping it here shares no context with the workflow body.
            async with asyncio.timeout_at(effective):
                item = await aiter.__anext__()
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            with contextlib.suppress(Exception):
                await aiter.aclose()  # type: ignore[attr-defined]
            raise timeout_error() from exc
        if first_deadline is not None and _is_first_response(item):
            first_deadline = None
        if activity_check(item):
            deadline = loop.time() + timeout
        yield item


def _is_first_response(item: Any) -> bool:
    kind = item.get("type")
    if kind in {"ai_message", "content", "thinking"}:
        return bool(item.get("delta"))
    if kind == "content_replace":
        return bool(item.get("content"))
    return kind in _FIRST_RESPONSE_KINDS


def is_chat_run_activity(item: Any, chat_id: str) -> bool:
    return item.get("type") != "heartbeat" or human_interaction.has_pending(chat_id)
