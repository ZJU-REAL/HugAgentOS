"""Request schemas shared by the chat endpoint modules."""

from typing import List, Literal, Optional

from core.chat.schemas import ChatMode

from pydantic import BaseModel, Field, field_validator
from core.agent.constants import MAX_USER_QUESTIONS
from core.chat.constants import MESSAGE_CONTENT_MAX


class CreateChatRequest(BaseModel):
    """Request model for creating a chat session."""

    title: Optional[str] = Field("新对话", description="Chat session title")
    metadata: Optional[dict] = Field(default_factory=dict, description="Additional metadata")
    project_id: Optional[str] = Field(
        None, max_length=64, description="Create the chat inside this project"
    )


class UpdateChatRequest(BaseModel):
    """Request model for updating a chat session."""

    title: Optional[str] = Field(None, description="Chat session title")
    pinned: Optional[bool] = Field(None, description="Pin status")
    favorite: Optional[bool] = Field(None, description="Favorite status")
    metadata: Optional[dict] = Field(None, description="Additional metadata")
    project_id: Optional[str] = Field(
        None, max_length=64, description="Move the chat to this project; an explicit null takes it out"
    )


class UpdateSidebarOrderRequest(BaseModel):
    """Request model for persisting the sidebar's manual (drag-and-drop) order."""

    order: List[str] = Field(default_factory=list, description="Chat ids in manual order")


class MarkChatReadRequest(BaseModel):
    """Mark a chat read up to (and including) one of its messages."""

    message_id: str = Field(..., min_length=1, max_length=64)


class UserQuestionAnswerItem(BaseModel):
    """One browser answer correlated to the model's stable question id."""

    id: str = Field(..., min_length=1, max_length=64)
    # No numeric cap: which option ids are legal for this question — and how
    # many a multi-select may carry — is decided against the pending question
    # itself in ``user_questions.normalize_answers``.
    selected: List[str] = Field(default_factory=list)
    custom: Optional[str] = Field(None, max_length=2000)
    skipped: bool = False


class UserQuestionAnswerBody(BaseModel):
    # The ceiling is the domain's own question cap, imported rather than
    # restated: an answer set must match the pending questions one-for-one, so
    # a locally-invented bound here silently rejects otherwise valid rounds.
    answers: List[UserQuestionAnswerItem] = Field(..., min_length=1, max_length=MAX_USER_QUESTIONS)


class RerunOptions(BaseModel):
    """Optional current composer selection; omitted fields replay the saved turn."""

    model_provider_id: Optional[str] = Field(None, min_length=1, max_length=64)
    mode_slug: Optional[str] = Field(None, min_length=1, max_length=64)
    chat_mode: Optional[ChatMode] = None


class RegenerateRequest(RerunOptions):
    """Request body for regenerating an assistant response."""

    message_index: int = Field(
        ..., description="0-based index of the assistant message in the chat; used without message_id"
    )
    message_id: Optional[str] = Field(None, max_length=64, description="The assistant message")


class EditAndResendRequest(RerunOptions):
    """Request body for editing a user message and regenerating."""

    message_index: int = Field(
        ..., description="0-based index of the user message in the chat; used without message_id"
    )
    message_id: Optional[str] = Field(None, max_length=64, description="The user message")
    new_content: str = Field(
        ...,
        min_length=1,
        max_length=MESSAGE_CONTENT_MAX,
        description="New content for the user message",
    )


class FeedbackRequest(BaseModel):
    # adopt | revise | reject; legacy like / dislike are still accepted (like → adopt, dislike → reject).
    rating: str
    reasons: Optional[List[str]] = Field(None, description="需修改 / 不满意的主要问题：accuracy（模型回答不准确）/ source（数据获取来源不准确）/ calculation（数据统计计算错误）/ definition（数据口径出错）/ intent（模型误解用户意图）/ efficiency（模型回答效率低）")
    comment: Optional[str] = Field(None, max_length=2000)
    chat_id: Optional[str] = None


class FileConfirmBody(BaseModel):
    confirm_id: str = Field(..., description="工具返回的 awaiting confirm_id")
    decision: str = Field(
        ..., description="allow | allow_session | deny | choice | skip（后两者为建站设计三选一）"
    )
    option_id: Optional[str] = Field(None, description="decision=choice 时必填：选中的设计方案 id")


class SteerChatRunRequest(BaseModel):
    steer_id: str = Field(..., min_length=1, max_length=64, description="前端待发送卡片 ID")
    # Bounded by chat_steer_queue.message (CHECK length <= 10000, see
    # core/chat/steering/queue.py); raising it needs a schema migration first.
    message: str = Field(..., min_length=1, max_length=10000, description="追加给当前 run 的指令")
    delivery_mode: Literal["steer", "followUp", "nextRun"] = "steer"
    replace_latest: bool = True

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message cannot be empty")
        return value
