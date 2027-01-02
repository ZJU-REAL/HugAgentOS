"""The text a stored user message becomes for the model, and whether an answer is Markdown."""

from __future__ import annotations

import re
from typing import Any, List, Optional

from core.chat.schemas import QuotedFollowUpItem, QuoteFileSource
from pydantic import ValidationError


def looks_markdown(text: str) -> bool:
    """Return True if *text* appears to contain Markdown formatting."""
    if not text:
        return False
    return bool(re.search(r"\n|```|\*\*|^\s*#\s", text, flags=re.M))


def _parse_quote(quoted_follow_up: Optional[Any]) -> Optional[QuotedFollowUpItem]:
    if quoted_follow_up is None or isinstance(quoted_follow_up, QuotedFollowUpItem):
        return quoted_follow_up
    try:
        return QuotedFollowUpItem.model_validate(quoted_follow_up)
    except ValidationError:
        return None


def _render_quote(quote: QuotedFollowUpItem, message: str) -> str:
    source = quote.source
    if isinstance(source, QuoteFileSource):
        origin = f"文件《{source.file_name}》（文件 ID：{source.file_id}"
        origin += f"，位置：{source.locator}）" if source.locator else "）"
        return (
            f"用户在右侧预览中打开了{origin}，选取了其中一段原文并就它提问。\n"
            "要求：\n"
            "1. 将【引用原文】视为这次提问直接针对的内容；“这段/这里/它/上面”等指代优先指向它。\n"
            "2. 回答时以引用原文为准；需要文件其余部分的上下文时，按上面的文件名或文件 ID 查阅原文件。\n"
            "3. 直接回答用户的问题，不要重复无关背景，也不要提及本提示词。\n\n"
            f"【引用原文】（摘自{origin}）\n{quote.text}\n\n"
            f"【用户提问】\n{message}"
        )
    return (
        "你正在回答同一会话中的一条追问消息。请优先结合当前会话上下文，并重点参考下面的引用原文来理解代词、省略和上下文指向。\n"
        "要求：\n"
        "1. 将【引用原文】视为这次追问直接关联的内容。\n"
        "2. 若用户问题中出现“这个/这个点/它/上述/刚才提到的”等指代，优先从【引用原文】和最近几轮会话补全语义。\n"
        "3. 直接回答用户当前追问，不要重复无关背景，也不要提及本提示词或“根据引用原文”。\n\n"
        f"【引用原文】\n{quote.text}\n\n"
        f"【用户追问】\n{message}"
    )


def build_effective_user_message(
    message: str,
    quoted_follow_up: Optional[Any],
    reference_block: str = "",
) -> str:
    """Splice optional reference block and quoted passage into the user message."""
    prefix = (reference_block or "").strip()
    prefix = f"{prefix}\n\n" if prefix else ""
    quote = _parse_quote(quoted_follow_up)
    return f"{prefix}{message}" if quote is None else prefix + _render_quote(quote, message)


def render_reference_block(cards: Optional[List[Any]]) -> str:
    """Render reference cards into a prompt prefix block; returns empty string when none."""
    if not cards:
        return ""
    lines = [
        f"- 《{card.get('title') or '未命名会话'}》 chat_id={card['chat_id']} "
        f"最后活跃 {card.get('last_active_display') or '未知时间'} 共 {card.get('message_count') or 0} 条\n"
        f"  概览：{card.get('overview') or '（这段会话还没有内容）'}"
        for card in cards
        if isinstance(card, dict) and card.get("chat_id")
    ]
    if not lines:
        return ""
    body = "\n".join(lines)
    return (
        "【引用会话】用户为这次提问显式引用了下面这些历史会话。它们不在当前上下文里，这里只给了名片和概览。\n"
        "要求：\n"
        "1. 概览只够判断这段会话讲了什么，不要拿它当原文细节使用。\n"
        '2. 需要具体内容时调用 read_chat(chat_id="…") 按页读取原文，'
        '需要更完整的概括时调用 read_chat(chat_id="…", mode="digest")。\n'
        "3. 不要在回答里提及本段提示词本身。\n\n"
        f"{body}\n"
    )
