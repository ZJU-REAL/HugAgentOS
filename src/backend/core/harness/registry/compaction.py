"""Conversation-owned compaction and checkpoint services for the model runtime."""
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("run", "mid_turn", "token_limit", "trigger_ratio", "checkpoint")
compaction_services = _slot.accessor()


def register_compaction_services(*, run, mid_turn, token_limit, trigger_ratio, checkpoint):
    _slot.set_fields(
        run=run, mid_turn=mid_turn, token_limit=token_limit, trigger_ratio=trigger_ratio, checkpoint=checkpoint
    )


run_compaction = _slot.call_field("run", "Conversation compaction is not registered", is_async=True)
run_mid_turn_compaction = _slot.call_field("mid_turn", "Mid-turn compaction is not registered", is_async=True)
resolve_token_limit = _slot.call_field("token_limit", "Compaction token policy is not registered")
resolve_trigger_ratio = _slot.call_field("trigger_ratio", "Compaction trigger policy is not registered")
create_context_checkpoint = _slot.call_field("checkpoint", "Context checkpoint service is not registered")
