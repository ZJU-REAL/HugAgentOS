"""Evolution implementation of the memory settlement boundary."""
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import ChatMessage, EvolutionEpisode
from core.evolution.settlement import settlement, settlement_runner, settlement_store
from core.evolution.constants import METADATA_KEY
from core.memory.outbox.settlement_port import register_memory_settlement


class EvolutionMemorySettlement:
    def report_writes(self, message_id, *, items, failed):
        settlement_runner.report_memory_writes(message_id, items=items, failed=failed)

    def update_entry_text(self, message_id, handle, text):
        return settlement_store.update_entry_text(message_id, handle, text)

    def build_summary(self, message_id, *, session_factory, items, failed):
        settlement_runner.acknowledge_durable_settlement(message_id)
        with session_factory() as db:
            episode = db.query(EvolutionEpisode.episode_id).filter(
                EvolutionEpisode.message_id == message_id
            ).first()
        return settlement.settle_turn(
            message_id=message_id,
            episode_id=str(episode[0]) if episode is not None else "",
            memory_entries=items, memory_failed=failed, memory_enabled=True,
        ).to_dict()

    def write_summary(self, db, message_id, summary):
        # Called inside the outbox acknowledgement transaction. Never commit here.
        if not isinstance(summary, dict):
            raise RuntimeError("settlement result is missing its durable summary")
        if not merge_json(db, ChatMessage.extra_data, ChatMessage.message_id == message_id, {METADATA_KEY: summary}):
            raise RuntimeError("assistant message is not durable yet; settlement will retry")


def register() -> None:
    register_memory_settlement(EvolutionMemorySettlement())
