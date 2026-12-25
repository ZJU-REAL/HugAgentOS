"""Host-provided model operations used by capability and evolution domains."""
from __future__ import annotations
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("prompt_reader", "prompt_renderer", "text_agent", "environment")
registration_state = _slot.accessor()


def register_model_services(*, prompt_reader, prompt_renderer, text_agent, environment) -> None:
    _slot.set_fields(
        prompt_reader=prompt_reader, prompt_renderer=prompt_renderer, text_agent=text_agent, environment=environment
    )


active_prompt_versions = _slot.call_field("prompt_reader", "Model services are not registered")
render_prompt_part = _slot.call_field("prompt_renderer", "Prompt rendering service is not registered")
run_text_agent = _slot.call_field("text_agent", "Text review agent is not registered", is_async=True)
model_environment = _slot.call_field("environment", "Model configuration environment is not registered")
