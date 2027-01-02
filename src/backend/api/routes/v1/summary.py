"""Conversation summary API routes."""

from typing import List, Dict
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from core.foundation.auth.backend import get_current_user, UserContext
from core.foundation.infra.responses import success_response
from core.models.completions.summarizer import get_summarizer
from core.foundation.infra.exceptions import BadRequestError

router = APIRouter(prefix="/v1/summary", tags=["Summary"])


class SummarizeRequest(BaseModel):
    """Request model for conversation summarization."""
    messages: List[Dict[str, str]] = Field(
        ...,
        description="List of conversation messages with 'role' and 'content'"
    )


@router.post("", summary="生成对话摘要")
async def summarize_conversation(
    request: SummarizeRequest,
    user: UserContext = Depends(get_current_user)
):
    """为一段对话生成简洁的标题摘要。

    调用 LLM 分析消息列表并生成不超过 20 字的标题；生成失败时回退为首条
    用户消息截断或「新对话」。
    """
    if not request.messages:
        raise BadRequestError(
            message="Messages list cannot be empty",
            data={"provided_messages": len(request.messages)}
        )

    summarizer = get_summarizer()
    if not summarizer.enabled:
        return success_response(
            data={"summary": None, "enabled": False},
            message="Summary feature is disabled"
        )

    summary = await summarizer.summarize_conversation(request.messages)

    if not summary:
        user_texts = (
            m["content"] for m in request.messages if m.get("role") == "user" and m.get("content")
        )
        summary = next(user_texts, "新对话")[:18]

    return success_response(
        data={"summary": summary, "enabled": True},
        message="Summary generated successfully"
    )
