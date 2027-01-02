"""What it takes to build one chat model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from core.models.config import ResolvedModelConfig
from core.models.constants import MODEL_TIMEOUT_SECONDS


@dataclass(frozen=True)
class ChatModelOptions:
    """One endpoint, the facts recorded about it, and what the caller asks of the model.

    ``disable_thinking`` is the caller's intent; ``thinking_off`` is how this endpoint turns
    thinking off (``extra_config.thinking_off``, see :mod:`core.models.thinking.thinking_off`).
    ``context_size`` None means the window configured for the model's name.
    """

    model: str
    temperature: float
    max_tokens: Optional[int]
    base_url: str
    api_key: str
    provider: str = "openai_compatible"
    provider_extra: dict = field(default_factory=dict)
    stream: bool = False
    context_size: Optional[int] = None
    api_protocol: Optional[str] = None
    disable_thinking: bool = False
    thinking_off: Optional[str] = None
    reasoning_effort: str | int | None = None
    reasoning_effort_is_wire: bool = False
    reasoning_field: str = ""
    # Not taken from the model row: old rows still hold limits too short for a stream.
    timeout: float = MODEL_TIMEOUT_SECONDS

    @classmethod
    def from_resolved(cls, resolved: ResolvedModelConfig, **choices: Any) -> "ChatModelOptions":
        """Options for a configured model; ``choices`` are the caller's own fields."""
        extra = resolved.extra or {}
        return cls(
            # The SDK takes the bare model name; "openai:" is an AgentScope 1.x routing prefix.
            model=resolved.model_name.replace("openai:", ""),
            temperature=resolved.temperature,
            max_tokens=resolved.max_tokens,
            base_url=resolved.base_url,
            api_key=resolved.api_key,
            provider=resolved.provider,
            provider_extra=resolved.provider_extra or {},
            api_protocol=extra.get("api_protocol"),
            reasoning_effort_is_wire="reasoning_effort_levels" in extra,
            reasoning_field=extra.get("reasoning_field") or "",
            **choices,
        )
