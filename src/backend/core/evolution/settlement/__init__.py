"""The turn card: which memories a turn wrote.

``settlement_runner`` waits for the evidence and the memory jobs of a turn, ``settlement`` builds the
card, ``settlement_store`` keeps it on the message. ``memory_adapter`` registers this with
``core.memory.outbox``.
"""
