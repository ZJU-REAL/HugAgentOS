"""Replace the older part of a chat's history with a summary.

``service.py`` loads the history a turn starts from and decides when to compact;
``coordinator.py`` runs one compaction under a lease (``snapshots.py`` takes it,
``checkpoints.py`` publishes the result). ``post_turn.py`` and ``manual.py`` are the triggers
outside a running turn. How rows are split and rendered is ``core.agent.context.compaction``.
"""
