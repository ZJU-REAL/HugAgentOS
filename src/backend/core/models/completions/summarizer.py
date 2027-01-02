"""Conversation summarization service using LLM."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional

from core.foundation.config.settings import settings
from core.models.completions.endpoint import Endpoint
from core.models.completions.single_turn import complete
from core.models.config import ModelConfigService

_LOGGER = logging.getLogger(__name__)


def _resolve_summarizer_endpoint() -> Optional[Endpoint]:
    try:
        cfg = ModelConfigService.get_instance().resolve("summarizer")
        if cfg and cfg.base_url and cfg.api_key and cfg.model_name:
            return Endpoint.from_resolved(cfg)
    except Exception as exc:
        _LOGGER.debug("ModelConfigService unavailable for summarizer: %s", exc)
    return None


class ConversationSummarizer:
    """Generate concise titles for conversations using LLM."""

    def __init__(self):
        self.enabled = settings.llm.enable_summary
        self.max_rounds = settings.llm.summary_max_rounds
        if not self.enabled:
            _LOGGER.info("Summary feature disabled via ENABLE_SUMMARY env var")

    def _build_summary_prompt(self, messages: List[Dict[str, str]]) -> str:
        user_msgs = [m["content"] for m in messages if m.get("role") == "user"][: self.max_rounds]
        asst_msgs = [m["content"] for m in messages if m.get("role") == "assistant"][: self.max_rounds]
        lines = []
        for i, (u, a) in enumerate(zip(user_msgs, asst_msgs), 1):
            lines.append(f"用户 {i}: {u}")
            if a:
                lines.append(f"助手 {i}: {a[:200]}")
        if len(user_msgs) > len(asst_msgs):
            lines.append(f"用户 {len(user_msgs)}: {user_msgs[-1]}")
        conversation_text = ("\n".join(lines) + "\n") if lines else ""
        return (
            f"请为以下对话生成一个简洁的标题摘要（不超过20个字）。\n\n"
            f"对话内容：\n{conversation_text}\n"
            "要求：\n1. 标题要简洁明了，突出对话的核心主题\n2. 不超过20个字\n3. 使用中文\n"
            '4. 不要包含"对话"、"聊天"等词\n5. 直接输出标题，不要其他解释\n\n标题：'
        )

    async def summarize_conversation(self, messages: List[Dict[str, str]], timeout: int = 30) -> str | None:
        if not self.enabled or not messages:
            return None
        if (endpoint := _resolve_summarizer_endpoint()) is None:
            _LOGGER.debug("Summarization skipped: model not configured")
            return None
        try:
            result = await complete(
                endpoint, self._build_summary_prompt(messages), temperature=0.3, max_tokens=2048, timeout=timeout,
            )
            summary = result.text.strip('"\'。！？,.!? \n\t')[:30]
            _LOGGER.info("Generated summary: %s", summary)
            return summary or None
        except Exception as e:
            _LOGGER.error("Failed to generate summary: %s", e)
            return None


def get_summarizer() -> ConversationSummarizer:
    if process_state().summarizer is None:
        process_state().summarizer = ConversationSummarizer()
    return process_state().summarizer


@dataclass
class SummarizerState:
    summarizer: ConversationSummarizer | None = None


_STATE = SummarizerState()


def process_state() -> SummarizerState:
    return _STATE
