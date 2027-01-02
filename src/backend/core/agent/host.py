"""What the packages below need from this one, registered at startup."""

from core.agent.mcp.lifetime import discover
from core.agent.prompt_pool import kinds as prompt_kinds
from core.agent.prompt_pool import versions as prompt_versions
from core.agent.prompt_pool.rendering import render_active_prompt_part
from core.agent.review_text_agent import run_text_agent
from core.foundation.harness.registry.core_services import register_model_services
from core.foundation.harness.registry.mcp_services import register_mcp_client_factory
from core.models.mcp_env import mcp_env_overlay


def active_prompt_versions():
    versions = []
    for kind in list(prompt_kinds.KIND_SPECS):
        try:
            active = prompt_versions.get_active_version(kind)
        except Exception:
            continue
        if active:
            versions.append((kind, active))
    return versions


def register():
    register_mcp_client_factory(discover)
    register_model_services(
        prompt_reader=active_prompt_versions,
        prompt_renderer=render_active_prompt_part,
        text_agent=run_text_agent,
        environment=mcp_env_overlay,
    )
