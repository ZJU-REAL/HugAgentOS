"""Normalize, measure and truncate context content."""

from __future__ import annotations
from collections.abc import Mapping
from enum import Enum
from typing import Any, Callable, Generic, Hashable, Optional, TypeVar

from core.foundation.harness.execution_manifest import canonical_json
from core.foundation.infra.text.text_bounds import largest_fitting
from core.foundation.infra.immutable import thaw_json
from core.agent.constants import PRUNED_OUTPUT_TEMPLATE, TOOL_RESULT_MODEL_FIELDS, TRUNCATABLE_BLOCK_TYPES
from core.foundation.harness.constants import POLICY_TAIL
from core.models.constants import IMAGE_TOKEN_RESERVE


def _is_image_block(block: Any) -> bool:
    return (
        isinstance(block, Mapping)
        and block.get("type") == "data"
        and isinstance(src := block.get("source"), Mapping)
        and str(src.get("media_type") or "").startswith("image/")
    )


def normalize_context_content(content: Any) -> Any:
    if hasattr(content, "model_dump"):
        return normalize_context_content(content.model_dump(mode="json"))
    if isinstance(content, Mapping):
        return {str(k): normalize_context_content(v) for k, v in content.items()}
    if isinstance(content, (list, tuple)):
        return [normalize_context_content(v) for v in content]
    return content


def content_key(content: Any) -> Optional[Hashable]:
    """A hashable image of content, equal exactly when the content is equal.

    Built by walking the value, never by serializing it: leaf strings are
    shared with the source and Python caches their hash on the object, so an
    unchanged block costs a walk of its structure rather than a pass over its
    bytes (a base64 image included). Every node is tagged by type, so values
    that compare equal across types (``1``, ``1.0``, ``True``) or containers
    of different shapes never share a key. Returns ``None`` for content with a
    leaf outside JSON's scalar types; such content is simply not memoized.
    """
    try:
        return _content_key(content)
    except TypeError:
        return None


def _content_key(value: Any) -> Hashable:
    cls = type(value)
    if cls is str:
        return value
    if cls is dict:
        return (
            dict,
            tuple(
                [
                    (key if type(key) is str else (type(key), key), _content_key(item))
                    for key, item in value.items()
                ]
            ),
        )
    if cls is list or cls is tuple:
        return (list, tuple([_content_key(item) for item in value]))
    if hasattr(value, "model_dump"):
        return _content_key(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return _content_key(dict(value))
    if isinstance(value, (list, tuple)):
        return _content_key(list(value))
    if value is None or cls is int or cls is bool or isinstance(value, Enum):
        # Equal members are the same member, so they render alike.
        return (cls, value)
    if cls is float:
        # 0.0 == -0.0, yet they serialize differently.
        return (cls, repr(value))
    # Other leaves may compare equal while rendering differently
    # (Decimal("1.0") == Decimal("1.00")); such content is not memoized.
    raise TypeError(f"no content key for {cls.__name__}")


_Value = TypeVar("_Value")
_ABSENT: Any = object()


class PassMemo(Generic[_Value]):
    """Memo of a pure function across repeated passes over a changing sequence.

    Each pass (one model request's walk over the live context) looks values up
    by key; ``end_pass`` keeps only what that pass used. The memo therefore
    holds exactly the current context — no size limit to tune — and work per
    pass is proportional to what is new since the previous one.
    """

    __slots__ = ("_previous", "_current")

    def __init__(self) -> None:
        self._previous: dict[Hashable, _Value] = {}
        self._current: dict[Hashable, _Value] = {}

    def get(self, key: Optional[Hashable], compute: Callable[[], _Value]) -> _Value:
        if key is None:
            return compute()
        value = self._current.get(key, _ABSENT)
        if value is _ABSENT:
            value = self._previous.get(key, _ABSENT)
            if value is _ABSENT:
                value = compute()
            self._current[key] = value
        return value

    def end_pass(self) -> None:
        self._previous, self._current = self._current, {}


def tool_result_images(content: Any) -> list[Any]:
    if not isinstance(content, Mapping) or content.get("type") != "tool_result":
        return []
    output = content.get("output")
    return [b for b in output if _is_image_block(b)] if isinstance(output, (list, tuple)) else []


def image_token_reserve(content: Any) -> int:
    if isinstance(content, (list, tuple)):
        return sum(image_token_reserve(b) for b in content)
    if _is_image_block(content):
        return IMAGE_TOKEN_RESERVE
    if isinstance(content, Mapping) and content.get("type") == "tool_result":
        return image_token_reserve(content.get("output", content.get("content")))
    return 0


def model_facing_tool_result(content: Mapping[str, Any]) -> dict[str, Any]:
    return {k: content[k] for k in TOOL_RESULT_MODEL_FIELDS if k in content}


def estimate_context_tokens(content: Any) -> int:
    """Deterministic conservative estimate without provider-specific imports."""
    return estimate_normalized_tokens(normalize_context_content(content))


def estimate_normalized_tokens(content: Any) -> int:
    """``estimate_context_tokens`` for content already normalized to JSON values."""
    if content is None:
        return 0
    if isinstance(content, Mapping) and content.get("type") == "tool_result":
        content = model_facing_tool_result(content)
    if isinstance(content, str):
        return max(1, (len(content.encode("utf-8")) + 3) // 4) if content else 0
    if isinstance(content, Mapping) and content.get("type") == "data":
        return IMAGE_TOKEN_RESERVE
    if tool_result_images(content):
        # Count image reserves recursively instead of tokenizing their base64
        # inside the enclosing tool-result JSON.
        return estimate_normalized_tokens({**content, "output": []}) + sum(
            estimate_normalized_tokens(block) for block in content["output"]
        )
    if isinstance(content, list):
        return sum(estimate_normalized_tokens(item) for item in content)
    return max(1, (len(canonical_json(content).encode("utf-8")) + 3) // 4)


def truncate_text(text: str, max_tokens: int, *, tail_only: bool = False) -> str:
    if not text or max_tokens <= 0:
        return ""
    max_bytes = max(4, max_tokens * 4)
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    if tail_only:
        return text.encode("utf-8")[-max_bytes:].decode("utf-8", errors="ignore")
    if max_bytes < 40:
        return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    marker = "\n[… omitted …]\n"
    body = max(2, max_bytes - len(marker))
    head0 = max(1, int(body * 0.6))
    tail0 = max(1, body - head0)

    def joined(total: int) -> str:
        head = min(head0, max(total // 2, total - tail0))
        return text[:head] + marker + text[-(total - head) :]

    return joined(largest_fitting(2, head0 + tail0, lambda t: len(joined(t).encode("utf-8")) <= max_bytes))


def _flatten_block(block: Any) -> str:
    if isinstance(block, Mapping) and block.get("text") is not None:
        return str(block["text"])
    return block if isinstance(block, str) else canonical_json(block)


def truncate_content(content: Any, max_tokens: int, policy: str) -> Any:
    if max_tokens <= 0:
        return ""
    tail_only = policy == POLICY_TAIL
    if isinstance(content, str):
        return truncate_text(content, max_tokens, tail_only=tail_only)
    if isinstance(content, Mapping):
        mutable = thaw_json(content)
        if str(mutable.get("type") or "") not in TRUNCATABLE_BLOCK_TYPES:
            return mutable
        for key in ("output", "content", "text"):
            value = mutable.get(key)
            if isinstance(value, str):
                overhead = estimate_context_tokens({**mutable, key: ""})
                mutable[key] = truncate_text(value, max(1, max_tokens - overhead), tail_only=tail_only)
                return mutable
            if key == "output" and isinstance(value, (list, Mapping)):
                if images := tool_result_images(mutable):
                    text = "\n".join(_flatten_block(b) for b in value if b not in images)
                    output = [{"type": "text", "text": ""}, *images]
                    overhead = estimate_context_tokens({**mutable, key: output})
                    output[0]["text"] = truncate_text(text, max(1, max_tokens - overhead), tail_only=tail_only)
                    mutable[key] = output
                    return mutable
                flattened = "\n".join(_flatten_block(b) for b in value) if isinstance(value, list) else canonical_json(value)
                overhead = estimate_context_tokens({**mutable, key: ""})
                mutable[key] = truncate_text(flattened, max(1, max_tokens - overhead), tail_only=tail_only)
                return mutable
        return mutable
    return thaw_json(content)


def prune_tool_output(content: Any, original_tokens: int) -> Any:
    mutable = thaw_json(content)
    if not isinstance(mutable, dict) or str(mutable.get("type") or "") != "tool_result":
        raise ValueError("only tool_result content can be pruned")
    placeholder = PRUNED_OUTPUT_TEMPLATE.format(tokens=original_tokens)
    if images := tool_result_images(mutable):
        mutable["output"] = [{"type": "text", "text": placeholder}, *images]
        return mutable
    for key in ("output", "content", "text"):
        if key in mutable:
            mutable[key] = placeholder
            return mutable
    mutable["output"] = placeholder
    return mutable
