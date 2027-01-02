"""What higher packages of core supply to the packages below them.

The agent supplies prompts and single model calls, runs supply cancellation, the chat supplies
compaction and the hooks of its runs.
"""

from __future__ import annotations

from core.foundation.harness.registry.slots import BundleSlot

_services = BundleSlot(
    "prompt_reader", "prompt_renderer", "text_agent", "environment",
    "cancel", "cancel_in_session",
    "compact", "compact_mid_turn", "token_limit", "trigger_ratio", "checkpoint",
    "steering",
)  # fmt: skip
registration_state = _services.accessor()


def register_model_services(*, prompt_reader, prompt_renderer, text_agent, environment) -> None:
    _services.set_fields(
        prompt_reader=prompt_reader,
        prompt_renderer=prompt_renderer,
        text_agent=text_agent,
        environment=environment,
    )


active_prompt_versions = _services.call_field("prompt_reader", "Model services are not registered")
render_prompt_part = _services.call_field(
    "prompt_renderer", "Prompt rendering service is not registered"
)
run_text_agent = _services.call_field(
    "text_agent", "Text review agent is not registered", is_async=True
)
model_environment = _services.call_field(
    "environment", "Model configuration environment is not registered"
)


def register_run_cancellation(cancel, *, cancel_in_session) -> None:
    """``cancel_in_session`` keeps the caller's transaction boundary."""
    _services.set_fields(cancel=cancel, cancel_in_session=cancel_in_session)


cancel_run = _services.call_field(
    "cancel", "Run cancellation service is not registered", is_async=True
)
cancel_run_in_session = _services.call_field(
    "cancel_in_session", "Transactional run cancellation service is not registered"
)


def register_compaction_services(*, run, mid_turn, token_limit, trigger_ratio, checkpoint) -> None:
    _services.set_fields(
        compact=run,
        compact_mid_turn=mid_turn,
        token_limit=token_limit,
        trigger_ratio=trigger_ratio,
        checkpoint=checkpoint,
    )


run_compaction = _services.call_field(
    "compact", "Conversation compaction is not registered", is_async=True
)
run_mid_turn_compaction = _services.call_field(
    "compact_mid_turn", "Mid-turn compaction is not registered", is_async=True
)
resolve_token_limit = _services.call_field(
    "token_limit", "Compaction token policy is not registered"
)
resolve_trigger_ratio = _services.call_field(
    "trigger_ratio", "Compaction trigger policy is not registered"
)
create_context_checkpoint = _services.call_field(
    "checkpoint", "Context checkpoint service is not registered"
)


def register_steering_policy(factory) -> None:
    _services.set_fields(steering=factory)


create_steering_policy = _services.call_field("steering", "Run steering policy is not registered")
