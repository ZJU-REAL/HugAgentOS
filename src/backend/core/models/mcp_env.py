"""The model configuration as the environment variables MCP server processes read."""

from __future__ import annotations

from core.models.config import ModelConfigService
from core.models.retrieval.embedding_facts import stored_spec


def mcp_env_overlay() -> dict[str, str]:
    """Map active role configs to the legacy env var names expected by MCP servers."""
    service = ModelConfigService.get_instance()
    overlay: dict[str, str] = {}
    if main := service.resolve("main_agent"):
        overlay.update(
            {
                "MODEL_URL": main.base_url,
                "API_KEY": main.api_key,
                "BASE_MODEL_NAME": main.model_name,
                "OPENAI_API_BASE": main.base_url,
                "OPENAI_BASE_URL": main.base_url,
                "OPENAI_API_KEY": main.api_key,
            }
        )
    if embed := service.resolve("embedding"):
        overlay.update(
            {
                "MEM0_EMBED_URL": embed.base_url,
                "MEM0_EMBED_MODEL": embed.model_name,
                "MEM0_EMBED_API_KEY": embed.api_key,
            }
        )
        if spec := stored_spec(embed.extra, embed.base_url, embed.model_name):
            overlay["MEM0_EMBED_DIMS"] = str(spec.dim)
    if reranker := service.resolve("reranker"):
        overlay.update(
            {
                "RERANKER_URL": reranker.base_url,
                "RERANKER_MODEL": reranker.model_name,
                "RERANKER_API_KEY": reranker.api_key,
            }
        )
    return overlay
