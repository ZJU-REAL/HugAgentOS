# -*- coding: utf-8 -*-
"""AgentScope step-boundary compaction backed by the shared checkpoint pipeline."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Dict, List, Optional, Sequence

from agentscope.agent import ContextConfig
from agentscope.message import DataBlock, TextBlock, ToolResultBlock
from agentscope.model import ChatUsage
from agentscope.workspace import Offloader
from core.agent.context.additions.parent_background import split_parent_background
from core.agent.context.budget.admission import enforce_context_budget
from core.agent.context.budget.estimation import estimate_context_budget, estimate_history_tokens
from core.agent.context.compaction import CompactionPhase
from core.agent.context.content import PassMemo, content_key
from core.agent.context.messages.history import session_to_msgs
from core.agent.loop.manifest_agent import ManifestBoundAgent
from core.foundation.config import settings as config
from core.foundation.db.threads import run_db
from core.foundation.harness.context_items import wrap_reminder
from core.foundation.harness.execution_manifest import stable_hash
from core.foundation.harness.registry import core_services

logger = logging.getLogger(__name__)
_OFFLOAD_REMINDER = "\n" + wrap_reminder(
    "The compressed context is offloaded to '{path}', you can refer to it when needed."
)


@dataclass(frozen=True)
class _MessageCursor:
    role: str
    blocks: tuple[str, ...]


def _content_blocks(row: Dict[str, Any]) -> list[Any]:
    content = row.get("content")
    return content if isinstance(content, list) else [content]


def _fingerprint_media(block: Any) -> Any:
    if not isinstance(block, dict):
        return block
    if block.get("type") == "data":
        source = block.get("source")
        if isinstance(source, dict) and isinstance(source.get("data"), str):
            return {**block, "source": {**source, "data": len(source["data"])}}
        return block
    if block.get("type") == "tool_result" and isinstance(output := block.get("output"), list):
        return {**block, "output": [_fingerprint_media(item) for item in output]}
    return block


def frozen_prompt_surface(agent: Any) -> tuple[str, Any]:
    return (
        str(getattr(agent, "_jx_compaction_system_prompt", "") or ""),
        getattr(agent, "_jx_compaction_tool_schemas", None),
    )


def bind_prompt_surface(agent: Any, base_prompt: str, surface: Any) -> None:
    """Let compaction measure the exact surface the latest model request used.

    The schema value is the generation's shared, read-only one: budget estimators
    memoize their measurement on it, so it is serialized once per generation.
    """
    instructions = str(getattr(surface, "skill_instructions", "") or "")
    agent._jx_compaction_system_prompt = (
        f"{base_prompt}\n{instructions}" if instructions else base_prompt
    )
    agent._jx_compaction_tool_schemas = getattr(surface, "model_tool_schemas", None)


def _cursor_block(block: Any) -> Any:
    """The part of a block whose change invalidates a usage observation."""
    if isinstance(block, dict) and block.get("type") == "tool_call":
        return {key: block.get(key) for key in ("type", "id", "name", "input")}
    return _fingerprint_media(block)


def _history_cursor(
    history: List[Dict[str, Any]],
    digests: PassMemo[str],
) -> tuple[_MessageCursor, ...]:
    """Fingerprint content, not Msg count or mutable SDK bookkeeping.

    Keep hashes rather than a second copy of potentially large tool outputs.
    Tool permission/execution state does not change the model's call payload.
    Media is fingerprinted by identity rather than payload for the same reason
    its tokens are reserved rather than counted: re-serializing and digesting a
    7 MB attachment cost 17 ms every time this ran, twice per reasoning step,
    for bytes that never change once a block is in context. ``digests``
    carries the previous pass's block digests, so only new blocks are hashed.
    """
    cursors = []
    for row in history:
        hashes = []
        for block in _content_blocks(row):
            block = _cursor_block(block)
            hashes.append(digests.get(content_key(block), lambda: stable_hash(block)))
        cursors.append(_MessageCursor(role=str(row.get("role") or "user"), blocks=tuple(hashes)))
    digests.end_pass()
    return tuple(cursors)


@dataclass(frozen=True)
class _ContextObservation:
    tokens: int
    cursor: tuple[_MessageCursor, ...]


class CompactingAgent(ManifestBoundAgent):
    """Agent whose step-boundary compaction uses the shared persisted engine."""

    offloader: Offloader | None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._jx_observation: Optional[_ContextObservation] = None
        self._jx_trigger_ratio: Optional[float] = None
        self._jx_compacted_cursor: Optional[tuple[_MessageCursor, ...]] = None

    async def _split_tool_result_for_compression(
        self,
        tool_result: ToolResultBlock,
    ) -> tuple[ToolResultBlock, ToolResultBlock | None]:
        kept, overflow = await self._split_tool_text(tool_result)
        if overflow is None:
            return kept, None

        notice = (
            "完整输出未保存，没有可读取的完整文件。"
            "请基于现有结果继续；如需缺失内容，缩小查询范围或分页重取，不要尝试读取不存在的文件。"
        )
        if self.offloader:
            output = tool_result.output
            if isinstance(output, list):
                output = [b for b in output if not self._is_image(b)]
            try:
                if path := await self.offloader.offload_tool_result(
                    self.state.session_id,
                    tool_result.model_copy(update={"output": output}),
                ):
                    notice = (
                        f"完整工具输出已保存到文件：{path}。"
                        "当前仅展示节选；需要时使用 Read 分页读取或 grep 定向搜索，不要一次性读回整个大文件。"
                    )
            except Exception as exc:
                logger.warning("[offloader] tool result unavailable kind=%s", type(exc).__name__)
        reminder = "\n<<<TRUNCATED>>>\n" + wrap_reminder(notice)
        blocks = [TextBlock(text=kept.output)] if isinstance(kept.output, str) else kept.output
        return kept.model_copy(update={"output": [*blocks, TextBlock(text=reminder)]}), None

    @staticmethod
    def _is_image(block: Any) -> bool:
        return isinstance(block, DataBlock) and block.source.media_type.startswith("image/")

    async def _split_tool_text(
        self,
        tool_result: ToolResultBlock,
    ) -> tuple[ToolResultBlock, ToolResultBlock | None]:
        output = tool_result.output
        if not isinstance(output, list):
            return await super()._split_tool_result_for_compression(tool_result)
        images = [b for b in output if self._is_image(b)]
        non_images = [b for b in output if not self._is_image(b)]
        if not images:
            return await super()._split_tool_result_for_compression(tool_result)
        if not non_images:
            return tool_result, None
        kept, overflow = await super()._split_tool_result_for_compression(
            tool_result.model_copy(update={"output": non_images})
        )
        if overflow is None:
            return tool_result, None
        return kept.model_copy(update={"output": [*kept.output, *images]}), overflow

    # ── Token metering ───────────────────────────────────────────────────────

    @cached_property
    def _cursor_digests(self) -> PassMemo[str]:
        return PassMemo()

    def _current_cursor(self) -> tuple[_MessageCursor, ...]:
        return _history_cursor(self._history_for_summary(), self._cursor_digests)

    def _save_to_context(self, blocks: Sequence[Any], usage: ChatUsage | None = None) -> None:
        super()._save_to_context(blocks, usage)
        if usage is not None:
            self.observe_context_tokens(usage.input_tokens, usage.output_tokens)

    def observe_context_tokens(self, prompt_tokens: int, completion_tokens: int) -> None:
        total = int(prompt_tokens or 0) + int(completion_tokens or 0)
        if total <= 0:
            return
        self._jx_observation = _ContextObservation(tokens=total, cursor=self._current_cursor())

    async def _measure_context_tokens(self) -> int:
        obs = self._jx_observation
        if obs is not None:
            history = self._history_for_summary()
            cursor = _history_cursor(history, self._cursor_digests)
            count = len(obs.cursor)
            if count == 0:
                trailing = history
            elif (
                len(cursor) >= count
                and cursor[: count - 1] == obs.cursor[:-1]
                and cursor[count - 1].role == obs.cursor[-1].role
                and cursor[count - 1].blocks[: len(obs.cursor[-1].blocks)] == obs.cursor[-1].blocks
            ):
                trailing = list(history[count:])
                if blocks := _content_blocks(history[count - 1])[len(obs.cursor[-1].blocks) :]:
                    trailing.insert(0, {"role": history[count - 1]["role"], "content": blocks})
            else:
                trailing = None
                self._jx_observation = None
            if trailing is not None:
                return obs.tokens + estimate_history_tokens(trailing)
        return self._estimate_prompt_tokens()

    def _estimate_prompt_tokens(self) -> int:
        system_prompt, tool_schema = frozen_prompt_surface(self)
        return estimate_context_budget(
            system_prompt=system_prompt,
            tool_schema=tool_schema,
            messages=self._history_for_summary(),
        )["total_estimated_tokens"]

    async def compress_context(
        self, context_config: ContextConfig | None = None, instructions=None
    ) -> None:
        del context_config
        await enforce_context_budget(self)
        if not config.settings.compaction.enabled:
            return
        try:
            limit, tokens = await self._should_compact()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[compaction] mid-turn measurement failed: %r", exc)
            return
        if limit is None or tokens < limit:
            return
        if not self.state.context:
            logger.warning(
                "[compaction] mid-turn skipped: context empty, %d tokens over limit %d",
                tokens,
                limit,
            )
            return

        if self._jx_compacted_cursor == self._current_cursor():
            logger.warning(
                "[compaction] mid-turn skipped: context content is unchanged since the last compaction (len=%d), a further summary cannot shrink it",
                len(self.state.context),
            )
            return

        chat_id = str(getattr(self.state, "chat_id", "") or "")
        logger.info(
            "[compaction] mid-turn triggered chat=%s tokens=%d limit=%d msgs=%d",
            chat_id or "(none)",
            tokens,
            limit,
            len(self.state.context),
        )

        parent_background, history = split_parent_background(self._history_for_summary())
        try:
            if chat_id:
                system_prompt, tool_schema = frozen_prompt_surface(self)
                replacement = await core_services.run_compaction(
                    chat_id,
                    history,
                    phase=CompactionPhase.MID_TURN,
                    budget_inputs={
                        "system_prompt": system_prompt,
                        "tool_schema": tool_schema,
                        "context_window": int(getattr(self.model, "context_size", 0) or 0),
                        "model_name": str(getattr(self.model, "model", "") or ""),
                        "model_provider_id": str(
                            getattr(self.state, "model_provider_id", "") or ""
                        ),
                    },
                )
            else:
                replacement = await core_services.run_mid_turn_compaction(chat_id, history)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[compaction] mid-turn engine failed: %r", exc)
            replacement = None

        if not replacement:
            logger.warning("[compaction] failed; preserving context for final budget admission")
            return
        await self._apply_replacement(replacement, head=parent_background)

    async def _context_offload_notice(self, dropped: list[Any]) -> str:
        if not self.offloader or not dropped:
            return ""
        try:
            if path := await self.offloader.offload_context(self.state.session_id, msgs=dropped):
                return _OFFLOAD_REMINDER.format(path=path)
        except Exception as exc:
            logger.warning("[compaction] offload unavailable kind=%s", type(exc).__name__)
        return "\n" + wrap_reminder(
            "压缩前的完整历史未保存，没有可读取的历史文件。请使用现有摘要与保留的消息继续，勿尝试读取不存在的文件。"
        )

    async def _should_compact(self) -> tuple[Optional[int], int]:
        limit = core_services.resolve_token_limit(
            int(getattr(self.model, "context_size", 0) or 0), ratio=self._jx_trigger_ratio
        )
        return (None, 0) if limit is None else (limit, await self._measure_context_tokens())

    def _history_for_summary(self) -> List[Dict[str, Any]]:
        history: List[Dict[str, Any]] = (
            [{"role": "user", "content": self.state.summary}] if self.state.summary else []
        )
        history.extend(msg_to_history_dict(m) for m in self.state.context)
        return history

    async def _apply_replacement(
        self, replacement: List[Dict[str, Any]], head: Dict[str, Any] | None = None
    ) -> None:
        dropped = list(self.state.context)
        replacement = [dict(m) for m in replacement]
        if replacement and (notice := await self._context_offload_notice(dropped)):
            replacement[0]["content"] = f"{replacement[0].get('content') or ''}" + notice
        if head is not None:
            replacement = [dict(head), *replacement]
        self.state.summary = ""
        self.state.context = await run_db(session_to_msgs, replacement)
        self._jx_observation = None
        self._jx_compacted_cursor = self._current_cursor()
        logger.info(
            "[compaction] mid-turn applied msgs=%d→%d",
            len(dropped),
            len(self.state.context),
        )


def msg_to_history_dict(msg: Any) -> Dict[str, Any]:
    content = getattr(msg, "content", None)
    if isinstance(content, list):
        content = [b.model_dump() if hasattr(b, "model_dump") else b for b in content]
    return {"role": getattr(msg, "role", "user"), "content": content}
