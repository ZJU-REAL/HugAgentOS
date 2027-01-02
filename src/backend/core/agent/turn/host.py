"""Register the chat turn, wrapped in durable compaction boundaries, with the run worker."""

from core.agent.turn import main_turn
from core.agent.turn.streaming.compaction_stream import stream_with_compaction
from core.chat.worker.lifecycle import register_chat_execution


def _stream_chat_workflow(**kwargs):
    return stream_with_compaction(main_turn.astream_chat_workflow, **kwargs)


def register():
    register_chat_execution(_stream_chat_workflow)
