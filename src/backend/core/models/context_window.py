"""Model context window policy.

Output headroom is carried once, as ``EFFECTIVE_CONTEXT_WINDOW_RATIO``, instead of
each layer subtracting its own guess at the model's ``max_tokens``.
"""

from __future__ import annotations

# Share of the window a request's input may occupy. The remainder is the single
# headroom allowance covering model output and protocol overhead.
EFFECTIVE_CONTEXT_WINDOW_RATIO = 0.95


def usable_context_window(context_window: int) -> int:
    """Input tokens a request may occupy in ``context_window``."""
    return max(0, int(context_window * EFFECTIVE_CONTEXT_WINDOW_RATIO))


def resolve_model_context_window(model_name: str) -> int:
    """Read the context window size from the Config admin platform's model configuration.

    Source of truth: ModelProvider.extra_config.context_length. **No default fallback**:
    unconfigured / empty model name / query failure all raise ``ValueError`` — a silent 128k
    fallback once made a real 256k model repeatedly trigger compression at half its window.
    Callers that can tolerate a missing window must catch it themselves.
    """
    if not model_name:
        raise ValueError(
            "无法解析模型上下文窗口：模型名为空。请检查模型配置（Config 后管 → 模型配置）。"
        )

    try:
        from core.models.config import ModelConfigService

        ctx_len = ModelConfigService.get_instance().get_context_length_by_model_name(model_name)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"查询模型 '{model_name}' 的上下文窗口配置失败：{exc}") from exc
    if ctx_len and ctx_len > 0:
        return ctx_len

    from core.models.labels import shown_model_name

    raise ValueError(
        f"模型 '{shown_model_name(model_name)}' 未配置 context_length（上下文窗口）。"
        "请到 Config 后管平台 → 模型配置中为该模型补齐真实上下文长度。"
    )
